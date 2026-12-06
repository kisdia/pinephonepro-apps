// SPDX-License-Identifier: GPL-2.0-only
/*
 * State-of-charge estimator for the RK818 fuel gauge.
 *
 * The hardware coulomb counter is the primary measurement. It drifts, so
 * it is pulled back to the truth at three anchors, each of which is only
 * used when the evidence for it is strong:
 *
 *   full   the charger terminates while the battery is at its full voltage
 *   rest   the PMIC captured a rested battery voltage (hours in suspend,
 *          or the phone was powered off), which maps to charge through the
 *          open-circuit voltage curve
 *   empty  the battery sags to its minimum voltage under load
 *
 * Everything here is integer arithmetic on plain values; see rk818_gauge.h
 * for units. The driver owns all register access.
 */

#ifdef __KERNEL__
#include <linux/errno.h>
#include <linux/math64.h>
#include <linux/string.h>
#else
#include <errno.h>
#include <string.h>
#define div64_s64(n, d)	((s64)(n) / (s64)(d))
#endif

#include "rk818_gauge.h"

/* Uncertainty of a rested voltage: ADC error plus sag from residual load. */
#define G_OCV_ERR_UV		20000
/* A rest anchor never moves the estimate by more than this in one go. */
#define G_REST_MAX_STEP_PM	80
#define G_REST_TOL_MIN_PM	10
#define G_REST_TOL_MAX_PM	150

/* Full-capacity learning needs a confident, low starting point. */
#define G_LEARN_MAX_SOC_PM	600
#define G_LEARN_MAX_TOL_PM	60
#define G_LEARN_MAX_AGE_S	(48 * 3600)
#define G_LEARN_STEP_PCT	3
#define G_FCC_MIN_PCT		50
#define G_FCC_MAX_PCT		110

/* Battery supplying the phone although USB power is present. */
#define G_DRAIN_UA		100000
#define G_DRAIN_CLEAR_UA	20000
#define G_DRAIN_SAMPLES		3

/* Near empty the voltage is trusted over the counter. */
#define G_EMPTY_SAMPLES		3
#define G_LOW_SOC_PM		100
#define G_LOW_GAP_PM		50
#define G_LOW_PULL_S_PER_PCT	20

#define G_FULL_SOC_PCT		95
#define G_RECHARGE_SOC_PCT	94
#define G_LEVEL_CRITICAL_PCT	3
#define G_LEVEL_LOW_PCT		15

static s64 g_clamp(s64 v, s64 lo, s64 hi)
{
	if (v < lo)
		return lo;
	if (v > hi)
		return hi;
	return v;
}

/**
 * rk818_gauge_ocv_to_permille - look up charge for an open-circuit voltage
 * @g: gauge
 * @ocv_uv: rested (or resistance-compensated) battery voltage
 * @slope_uv_per_pct: if not NULL, receives the local steepness of the curve
 *
 * A flat curve (small slope) means the voltage says little about charge;
 * callers use the slope to decide how far to trust the result.
 */
s32 rk818_gauge_ocv_to_permille(const struct rk818_gauge *g, s32 ocv_uv,
				s32 *slope_uv_per_pct)
{
	const struct rk818_gauge_ocv_point *t = g->cfg.ocv;
	int len = g->cfg.ocv_len;
	s32 dv, dsoc, slope, pm;
	int i;

	/* Find the segment [i-1, i] that contains ocv_uv, clamping at the ends. */
	for (i = 1; i < len - 1; i++) {
		if (ocv_uv >= t[i].ocv_uv)
			break;
	}

	dv = t[i - 1].ocv_uv - t[i].ocv_uv;
	dsoc = t[i - 1].soc_pct - t[i].soc_pct;
	slope = dsoc > 0 ? dv / dsoc : dv;
	if (slope < 1)
		slope = 1;
	if (slope_uv_per_pct)
		*slope_uv_per_pct = slope;

	if (ocv_uv >= t[i - 1].ocv_uv)
		return t[i - 1].soc_pct * 10;
	if (ocv_uv <= t[i].ocv_uv)
		return t[i].soc_pct * 10;

	pm = t[i].soc_pct * 10;
	pm += (s32)div64_s64((s64)(ocv_uv - t[i].ocv_uv) * dsoc * 10, dv);
	return pm;
}

s64 rk818_gauge_ocv_to_uah(const struct rk818_gauge *g, s32 ocv_uv)
{
	s32 pm = rk818_gauge_ocv_to_permille(g, ocv_uv, NULL);

	return div64_s64((s64)g->fcc_uah * pm, 1000);
}

/**
 * rk818_gauge_init - validate the configuration and reset the estimator
 * @g: gauge to initialise
 * @cfg: battery description; the OCV table must stay valid
 * @fcc_uah: full-charge capacity learned earlier, or 0 to use the design value
 *
 * Returns 0, or -EINVAL if the battery description is unusable.
 */
int rk818_gauge_init(struct rk818_gauge *g,
		     const struct rk818_gauge_config *cfg, s32 fcc_uah)
{
	s64 lo, hi;
	int i;

	if (!cfg->ocv || cfg->ocv_len < 2 || cfg->design_uah <= 0 ||
	    cfg->r_int_uohm < 0 || cfg->v_empty_uv <= 0)
		return -EINVAL;

	for (i = 1; i < cfg->ocv_len; i++) {
		if (cfg->ocv[i].ocv_uv >= cfg->ocv[i - 1].ocv_uv ||
		    cfg->ocv[i].soc_pct > cfg->ocv[i - 1].soc_pct)
			return -EINVAL;
	}

	memset(g, 0, sizeof(*g));
	g->cfg = *cfg;

	lo = (s64)cfg->design_uah * G_FCC_MIN_PCT / 100;
	hi = (s64)cfg->design_uah * G_FCC_MAX_PCT / 100;
	g->fcc_uah = (fcc_uah >= lo && fcc_uah <= hi) ? fcc_uah : cfg->design_uah;
	g->soc_pct = -1;
	g->prev_chg = RK818_GAUGE_CHG_NONE;
	return 0;
}

/* Notice the battery feeding the phone while a charger is attached. */
static void gauge_track_drain(struct rk818_gauge *g,
			      const struct rk818_gauge_sample *s)
{
	if (!s->usb_present) {
		g->drain_cnt = 0;
		g->idle_cnt = 0;
	} else if (s->ibat_ua < -G_DRAIN_UA) {
		if (g->drain_cnt < G_DRAIN_SAMPLES)
			g->drain_cnt++;
		g->idle_cnt = 0;
	} else if (s->ibat_ua > -G_DRAIN_CLEAR_UA) {
		if (g->idle_cnt < G_DRAIN_SAMPLES)
			g->idle_cnt++;
		if (g->idle_cnt >= G_DRAIN_SAMPLES)
			g->drain_cnt = 0;
	}
}

/*
 * Full anchor: the charge that went in since a known low point tells us the
 * real capacity of this (ageing) battery. Move a fraction of the way there.
 */
static void gauge_learn_fcc(struct rk818_gauge *g, s64 q_end)
{
	const s64 design = g->cfg.design_uah;
	const s64 step = design * G_LEARN_STEP_PCT / 100;
	s64 fcc = g->fcc_uah;
	s64 meas;

	if (g->learn_valid) {
		meas = div64_s64((q_end - g->learn_q0_uah) * 1000,
				 1000 - g->learn_soc0_pm);
		if (meas >= design * 40 / 100 && meas <= design * 120 / 100)
			fcc += g_clamp(div64_s64(meas - fcc, 2), -step, step);
	}

	g->fcc_uah = (s32)g_clamp(fcc, design * G_FCC_MIN_PCT / 100,
				  design * G_FCC_MAX_PCT / 100);
	g->learn_valid = false;
}

/*
 * Rest anchor: correct only the part of the disagreement that the voltage
 * can actually prove. On the flat middle of the curve 20 mV is several
 * percent, so small differences are left alone there.
 *
 * Returns true if this anchor started a capacity measurement.
 */
static bool gauge_rest_anchor(struct rk818_gauge *g, s64 *q, s32 ocv_uv)
{
	s32 slope, soc_ocv, soc_cc, tol, err, corr = 0;

	soc_ocv = rk818_gauge_ocv_to_permille(g, ocv_uv, &slope);
	soc_cc = (s32)div64_s64(*q * 1000, g->fcc_uah);
	tol = (s32)g_clamp(G_OCV_ERR_UV * 10 / slope, G_REST_TOL_MIN_PM,
			   G_REST_TOL_MAX_PM);

	err = soc_ocv - soc_cc;
	if (err > tol)
		corr = err - tol;
	else if (err < -tol)
		corr = err + tol;
	corr = (s32)g_clamp(corr, -G_REST_MAX_STEP_PM, G_REST_MAX_STEP_PM);

	*q += div64_s64((s64)g->fcc_uah * corr, 1000);

	/*
	 * Capacity learning measures the charge that goes in from here to
	 * full, so it needs the real state of charge at this point (from the
	 * voltage) but only differences of the counter. It therefore works
	 * even when the correction above was capped.
	 */
	if (soc_ocv > G_LEARN_MAX_SOC_PM || tol > G_LEARN_MAX_TOL_PM)
		return false;

	g->learn_valid = true;
	g->learn_q0_uah = *q;
	g->learn_soc0_pm = soc_ocv;
	g->learn_age_s = 0;
	return true;
}

/*
 * Empty anchor. At the minimum voltage the battery is empty whatever the
 * counter says. Just above it, on the steep bottom of the curve, converge
 * on the voltage-derived charge so the percentage does not fall off a cliff.
 *
 * Returns true when the battery is declared empty.
 */
static bool gauge_low_voltage(struct rk818_gauge *g,
			      const struct rk818_gauge_sample *s, s32 ocv_uv,
			      s64 *q)
{
	s32 soc_v, soc_cc;
	s64 gap, pull;
	u32 dt = s->dt_s > 60 ? 60 : s->dt_s;

	if (s->vbat_uv <= g->cfg.v_empty_uv) {
		if (g->empty_cnt < G_EMPTY_SAMPLES)
			g->empty_cnt++;
		if (g->empty_cnt >= G_EMPTY_SAMPLES) {
			*q = 0;
			return true;
		}
		return false;
	}
	g->empty_cnt = 0;

	soc_v = rk818_gauge_ocv_to_permille(g, ocv_uv, NULL);
	soc_cc = (s32)div64_s64(*q * 1000, g->fcc_uah);
	if (soc_v >= G_LOW_SOC_PM || soc_cc <= soc_v + G_LOW_GAP_PM)
		return false;

	gap = div64_s64((s64)g->fcc_uah * (soc_cc - soc_v - G_LOW_GAP_PM), 1000);
	pull = div64_s64((s64)g->fcc_uah * dt, 100 * G_LOW_PULL_S_PER_PCT);
	*q -= gap < pull ? gap : pull;
	return false;
}

static enum rk818_gauge_status
gauge_status(const struct rk818_gauge *g, const struct rk818_gauge_sample *s)
{
	if (!s->usb_present || g->drain_cnt >= G_DRAIN_SAMPLES)
		return RK818_GAUGE_STATUS_DISCHARGING;

	switch (s->chg) {
	case RK818_GAUGE_CHG_PRECHARGE:
	case RK818_GAUGE_CHG_FAST:
		return RK818_GAUGE_STATUS_CHARGING;
	case RK818_GAUGE_CHG_DONE:
		if (g->soc_pct >= G_FULL_SOC_PCT)
			return RK818_GAUGE_STATUS_FULL;
		return RK818_GAUGE_STATUS_NOT_CHARGING;
	default:
		return RK818_GAUGE_STATUS_NOT_CHARGING;
	}
}

/**
 * rk818_gauge_update - fold one hardware sample into the estimate
 * @g: gauge
 * @s: the sample
 * @r: what to report and which actions the driver must take
 */
void rk818_gauge_update(struct rk818_gauge *g,
			const struct rk818_gauge_sample *s,
			struct rk818_gauge_result *r)
{
	const s64 q_in = s->counter_uah;
	const s32 fcc_in = g->fcc_uah;
	bool charging = s->chg == RK818_GAUGE_CHG_PRECHARGE ||
			s->chg == RK818_GAUGE_CHG_FAST;
	bool full_now = false, empty_now = false, armed = false;
	s64 q = q_in, limit;
	s32 ocv_uv, target, step;

	memset(r, 0, sizeof(*r));

	gauge_track_drain(g, s);

	if (g->learn_valid) {
		g->learn_age_s += s->dt_s;
		if (g->learn_age_s > G_LEARN_MAX_AGE_S)
			g->learn_valid = false;
	}

	/* I * R in uV: uA * uOhm / 1e6 */
	ocv_uv = s->vbat_uv -
		 (s32)div64_s64((s64)s->ibat_ua * g->cfg.r_int_uohm, 1000000);

	/*
	 * The charger reports "done" for as long as it stays terminated, even
	 * if the battery drains again afterwards. Only the moment it
	 * terminates, at full voltage, proves the battery is full.
	 */
	if (s->chg == RK818_GAUGE_CHG_DONE &&
	    g->prev_chg != RK818_GAUGE_CHG_DONE && s->usb_present &&
	    s->vbat_uv >= g->cfg.v_full_uv) {
		gauge_learn_fcc(g, q);
		q = g->fcc_uah;
		full_now = true;
	} else if (s->relax_uv > 0) {
		armed = gauge_rest_anchor(g, &q, s->relax_uv);
	}

	if (s->ibat_ua < 0 && !full_now)
		empty_now = gauge_low_voltage(g, s, ocv_uv, &q);
	else
		g->empty_cnt = 0;

	/* Keep the counter inside the physically possible range. */
	if (q < 0)
		q = 0;
	limit = g->fcc_uah;
	if (charging && g->learn_valid)
		limit += g->fcc_uah / 10;
	if (q > limit)
		q = limit;

	/* Any rewrite of the counter breaks a capacity measurement in progress. */
	if (q != q_in && !armed)
		g->learn_valid = false;

	/* Smoothed percentage: follow the estimate without visible jumps. */
	target = (s32)div64_s64(q * 100 + g->fcc_uah / 2, g->fcc_uah);
	target = (s32)g_clamp(target, 0, 100);
	if (charging && target > 99)
		target = 99;

	if (full_now) {
		g->soc_pct = 100;
	} else if (empty_now) {
		g->soc_pct = 0;
	} else if (g->soc_pct < 0) {
		g->soc_pct = target;
	} else {
		step = 1 + (s32)(s->dt_s / 60);
		g->soc_pct += (s32)g_clamp(target - g->soc_pct, -step, step);
	}

	g->prev_chg = s->chg;

	r->soc_pct = g->soc_pct;
	r->charge_now_uah = q;
	r->charge_full_uah = g->fcc_uah;
	r->ocv_uv = ocv_uv;
	r->status = gauge_status(g, s);
	r->set_counter = q != q_in;
	r->fcc_changed = g->fcc_uah != fcc_in;
	r->want_recharge = s->chg == RK818_GAUGE_CHG_DONE && s->usb_present &&
			   g->soc_pct <= G_RECHARGE_SOC_PCT;

	if (empty_now || g->soc_pct <= G_LEVEL_CRITICAL_PCT)
		r->level = RK818_GAUGE_LEVEL_CRITICAL;
	else if (g->soc_pct <= G_LEVEL_LOW_PCT)
		r->level = RK818_GAUGE_LEVEL_LOW;
	else if (r->status == RK818_GAUGE_STATUS_FULL)
		r->level = RK818_GAUGE_LEVEL_FULL;
	else
		r->level = RK818_GAUGE_LEVEL_NORMAL;
}
