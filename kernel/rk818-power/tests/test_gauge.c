// SPDX-License-Identifier: GPL-2.0-only
/*
 * User-space tests for the RK818 state-of-charge estimator.
 *
 * The estimator (../rk818_gauge.c) is compiled unchanged. A small battery
 * model stands in for the hardware: it has a true capacity, the PinePhone
 * Pro open-circuit voltage curve, an internal resistance and a coulomb
 * counter that can be given an error.
 *
 *   make -C kernel/rk818-power/tests
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../rk818_gauge.h"

static int failures;
static int checks;

#define CHECK(cond, ...)						\
	do {								\
		checks++;						\
		if (!(cond)) {						\
			failures++;					\
			printf("  FAIL %s:%d: %s\n    ", __func__,	\
			       __LINE__, #cond);			\
			printf(__VA_ARGS__);				\
			printf("\n");					\
		}							\
	} while (0)

/* rk3399-pinephone-pro.dts, "bat" node */
static const struct rk818_gauge_ocv_point ppp_ocv[] = {
	{ 4308000, 100 }, { 4217000, 95 }, { 4161000, 90 }, { 4110000, 85 },
	{ 4066000, 80 },  { 4007000, 75 }, { 3974000, 70 }, { 3937000, 65 },
	{ 3896000, 60 },  { 3853000, 55 }, { 3827000, 50 }, { 3807000, 45 },
	{ 3793000, 40 },  { 3780000, 35 }, { 3768000, 30 }, { 3756000, 25 },
	{ 3740000, 20 },  { 3716000, 15 }, { 3689000, 10 }, { 3675000, 5 },
	{ 3400000, 0 },
};

#define DESIGN_UAH	3000000
#define R_INT_UOHM	150000
#define V_EMPTY_UV	3400000
#define V_FULL_UV	4200000

static const struct rk818_gauge_config ppp_cfg = {
	.ocv = ppp_ocv,
	.ocv_len = sizeof(ppp_ocv) / sizeof(ppp_ocv[0]),
	.design_uah = DESIGN_UAH,
	.r_int_uohm = R_INT_UOHM,
	.v_empty_uv = V_EMPTY_UV,
	.v_full_uv = V_FULL_UV,
};

/* ------------------------------------------------------------ battery model */

struct cell {
	double true_cap_uah;	/* real capacity of this battery */
	double q_uah;		/* real charge in it */
	double counter_uah;	/* what the coulomb counter believes */
	double counter_gain;	/* 1.0 = perfect; 1.03 = counts 3 % too much */
};

static double cell_ocv(const struct cell *c)
{
	double soc = 100.0 * c->q_uah / c->true_cap_uah;
	int n = ppp_cfg.ocv_len, i;

	if (soc >= 100.0)
		return ppp_ocv[0].ocv_uv;
	if (soc <= 0.0)
		return ppp_ocv[n - 1].ocv_uv;
	for (i = 1; i < n; i++) {
		if (soc >= ppp_ocv[i].soc_pct) {
			double f = (soc - ppp_ocv[i].soc_pct) /
				   (ppp_ocv[i - 1].soc_pct - ppp_ocv[i].soc_pct);
			return ppp_ocv[i].ocv_uv +
			       f * (ppp_ocv[i - 1].ocv_uv - ppp_ocv[i].ocv_uv);
		}
	}
	return ppp_ocv[n - 1].ocv_uv;
}

static double cell_soc(const struct cell *c)
{
	return 100.0 * c->q_uah / c->true_cap_uah;
}

/* Run a current for dt seconds and return the sample the driver would take. */
static struct rk818_gauge_sample cell_step(struct cell *c, int ibat_ua, int dt_s,
					   bool usb, enum rk818_gauge_chg chg)
{
	struct rk818_gauge_sample s = { 0 };
	double dq = (double)ibat_ua * dt_s / 3600.0;

	c->q_uah += dq;
	if (c->q_uah < 0)
		c->q_uah = 0;
	if (c->q_uah > c->true_cap_uah)
		c->q_uah = c->true_cap_uah;
	c->counter_uah += dq * c->counter_gain;

	s.counter_uah = (s64)c->counter_uah;
	s.ibat_ua = ibat_ua;
	s.vbat_uv = (s32)(cell_ocv(c) + (double)ibat_ua * R_INT_UOHM / 1e6);
	s.dt_s = dt_s;
	s.usb_present = usb;
	s.chg = chg;
	return s;
}

/* Apply the estimator's verdict the way the driver does. */
static void apply(struct cell *c, const struct rk818_gauge_result *r)
{
	if (r->set_counter)
		c->counter_uah = (double)r->charge_now_uah;
}

static void cell_init(struct cell *c, double cap_uah, double soc_pct)
{
	c->true_cap_uah = cap_uah;
	c->q_uah = cap_uah * soc_pct / 100.0;
	c->counter_uah = c->q_uah;
	c->counter_gain = 1.0;
}

static struct rk818_gauge new_gauge(s32 fcc_uah)
{
	struct rk818_gauge g;

	if (rk818_gauge_init(&g, &ppp_cfg, fcc_uah)) {
		printf("gauge init failed\n");
		exit(2);
	}
	return g;
}

/* -------------------------------------------------------------------- tests */

static void test_ocv_lookup(void)
{
	struct rk818_gauge g = new_gauge(0);
	s32 slope;

	CHECK(rk818_gauge_ocv_to_permille(&g, 4308000, NULL) == 1000, "top point");
	CHECK(rk818_gauge_ocv_to_permille(&g, 4400000, NULL) == 1000, "above the table");
	CHECK(rk818_gauge_ocv_to_permille(&g, 3400000, NULL) == 0, "bottom point");
	CHECK(rk818_gauge_ocv_to_permille(&g, 3000000, NULL) == 0, "below the table");
	CHECK(rk818_gauge_ocv_to_permille(&g, 3827000, NULL) == 500, "exact 50 %%");
	/* half way between 4110000 (85) and 4161000 (90) */
	CHECK(rk818_gauge_ocv_to_permille(&g, 4135500, &slope) == 875, "interpolation");
	CHECK(slope == 10200, "steep segment slope, got %d", slope);
	rk818_gauge_ocv_to_permille(&g, 3775000, &slope);
	CHECK(slope == 2400, "flat segment slope, got %d", slope);
	CHECK(rk818_gauge_ocv_to_uah(&g, 3827000) == DESIGN_UAH / 2, "uAh at 50 %%");
}

static void test_init_validation(void)
{
	static const struct rk818_gauge_ocv_point rising[] = {
		{ 3400000, 0 }, { 4300000, 100 },
	};
	struct rk818_gauge_config bad = ppp_cfg;
	struct rk818_gauge g;

	bad.ocv = rising;
	bad.ocv_len = 2;
	CHECK(rk818_gauge_init(&g, &bad, 0) == -EINVAL, "ascending table rejected");
	bad = ppp_cfg;
	bad.ocv_len = 1;
	CHECK(rk818_gauge_init(&g, &bad, 0) == -EINVAL, "one-point table rejected");
	bad = ppp_cfg;
	bad.design_uah = 0;
	CHECK(rk818_gauge_init(&g, &bad, 0) == -EINVAL, "zero capacity rejected");

	CHECK(rk818_gauge_init(&g, &ppp_cfg, 2500000) == 0 && g.fcc_uah == 2500000,
	      "saved capacity accepted");
	CHECK(rk818_gauge_init(&g, &ppp_cfg, 900000) == 0 && g.fcc_uah == DESIGN_UAH,
	      "implausible saved capacity falls back to design");
}

static void test_discharge_tracks_charge(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct cell c;
	int worst = 0, prev = 100, rises = 0, i;

	cell_init(&c, DESIGN_UAH, 100);
	for (i = 0; i < 4000 && cell_soc(&c) > 3.0; i++) {
		struct rk818_gauge_sample s =
			cell_step(&c, -900000, 10, false, RK818_GAUGE_CHG_NONE);
		int diff;

		rk818_gauge_update(&g, &s, &r);
		apply(&c, &r);
		diff = abs(r.soc_pct - (int)(cell_soc(&c) + 0.5));
		if (diff > worst)
			worst = diff;
		if (r.soc_pct > prev)
			rises++;
		prev = r.soc_pct;
		CHECK(r.status == RK818_GAUGE_STATUS_DISCHARGING, "status at step %d", i);
	}
	CHECK(worst <= 1, "tracks within 1 %%, worst error %d", worst);
	CHECK(rises == 0, "percentage never rises while discharging (%d rises)", rises);
}

/* The fault seen on the phone: "Full, 100 %" while the battery drains on USB. */
static void test_done_then_drain_on_usb(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s;
	struct cell c;
	bool recharge = false;
	int i;

	cell_init(&c, DESIGN_UAH, 99.5);
	c.counter_uah = DESIGN_UAH * 0.91;	/* counter has drifted 8.5 % low */

	s = cell_step(&c, 180000, 5, true, RK818_GAUGE_CHG_FAST);
	rk818_gauge_update(&g, &s, &r);
	apply(&c, &r);
	CHECK(r.status == RK818_GAUGE_STATUS_CHARGING, "charging before termination");
	CHECK(r.soc_pct <= 99, "never 100 %% while still charging, got %d", r.soc_pct);

	s = cell_step(&c, 100000, 5, true, RK818_GAUGE_CHG_DONE);
	rk818_gauge_update(&g, &s, &r);
	apply(&c, &r);
	CHECK(r.soc_pct == 100, "termination at full voltage sets 100 %%, got %d", r.soc_pct);
	CHECK(r.status == RK818_GAUGE_STATUS_FULL, "status Full at termination");
	CHECK(r.set_counter && r.charge_now_uah == DESIGN_UAH, "counter re-anchored to full");

	/* Charger stays "done"; the battery now supplies 750 mA for 25 minutes. */
	for (i = 0; i < 300; i++) {
		s = cell_step(&c, -750000, 5, true, RK818_GAUGE_CHG_DONE);
		rk818_gauge_update(&g, &s, &r);
		apply(&c, &r);
		if (i == 5)
			CHECK(r.status == RK818_GAUGE_STATUS_DISCHARGING,
			      "drain on USB is reported as Discharging");
		recharge |= r.want_recharge;
	}
	CHECK(abs(r.soc_pct - (int)(cell_soc(&c) + 0.5)) <= 1,
	      "percentage follows the drain: gauge %d, real %.1f", r.soc_pct, cell_soc(&c));
	CHECK(r.soc_pct < 95, "not pinned at full, got %d", r.soc_pct);
	CHECK(recharge, "driver is asked to restart charging");
}

static void test_done_at_low_voltage_is_not_full(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s;
	struct cell c;

	cell_init(&c, DESIGN_UAH, 80);
	s = cell_step(&c, 300000, 5, true, RK818_GAUGE_CHG_FAST);
	rk818_gauge_update(&g, &s, &r);
	s = cell_step(&c, 0, 5, true, RK818_GAUGE_CHG_DONE);
	rk818_gauge_update(&g, &s, &r);
	CHECK(!r.set_counter, "no re-anchor when 'done' arrives at %d uV", s.vbat_uv);
	CHECK(r.soc_pct == 80, "stays at 80 %%, got %d", r.soc_pct);
	CHECK(r.status == RK818_GAUGE_STATUS_NOT_CHARGING, "Not charging, not Full");
}

static void test_rest_anchor(void)
{
	struct rk818_gauge g;
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s = { 0 };

	/* Steep part of the curve: 85 % real, counter says 95 %. */
	g = new_gauge(0);
	s.counter_uah = DESIGN_UAH * 95 / 100;
	s.vbat_uv = 4110000;
	s.relax_uv = 4110000;
	s.dt_s = 3600;
	rk818_gauge_update(&g, &s, &r);
	/* slope 8.8 mV/% -> tolerance 2.2 %; error 10 % -> corrected by 7.8 % */
	CHECK(r.set_counter, "provable error is corrected");
	CHECK(r.charge_now_uah > DESIGN_UAH * 86 / 100 &&
	      r.charge_now_uah < DESIGN_UAH * 88 / 100,
	      "moved to just inside the tolerance band, got %lld", (long long)r.charge_now_uah);

	/* Flat part of the curve: 3775 mV is ~33 %, counter says 38 %. */
	g = new_gauge(0);
	s.counter_uah = DESIGN_UAH * 38 / 100;
	s.vbat_uv = s.relax_uv = 3775000;
	rk818_gauge_update(&g, &s, &r);
	/* slope 2.4 mV/% -> tolerance 8.3 %: a 5 % gap proves nothing */
	CHECK(!r.set_counter, "small gap on the flat curve is left alone");

	/* A wildly wrong reading can still only move the estimate by 8 %. */
	g = new_gauge(0);
	s.counter_uah = DESIGN_UAH * 90 / 100;
	s.vbat_uv = s.relax_uv = 3716000;	/* 15 % */
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.charge_now_uah == (s64)DESIGN_UAH * 82 / 100,
	      "single correction is capped at 8 %%, got %lld", (long long)r.charge_now_uah);
}

static void test_empty_anchor(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s = { 0 };
	int i;

	/* Counter claims 25 % but the battery is at its minimum voltage. */
	s.counter_uah = DESIGN_UAH / 4;
	s.vbat_uv = 3390000;
	s.ibat_ua = -1000000;
	s.dt_s = 5;
	for (i = 0; i < 2; i++) {
		rk818_gauge_update(&g, &s, &r);
		CHECK(r.soc_pct > 0, "one low sample is not enough (sample %d)", i);
	}
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.soc_pct == 0, "three samples at minimum voltage mean empty, got %d", r.soc_pct);
	CHECK(r.level == RK818_GAUGE_LEVEL_CRITICAL, "level Critical");
	CHECK(r.set_counter && r.charge_now_uah == 0, "counter zeroed");

	/* A brief dip that recovers must not empty the gauge. */
	g = new_gauge(0);
	s.counter_uah = DESIGN_UAH / 2;
	s.vbat_uv = 3390000;
	rk818_gauge_update(&g, &s, &r);
	s.vbat_uv = 3700000;
	s.ibat_ua = -300000;
	rk818_gauge_update(&g, &s, &r);
	s.vbat_uv = 3390000;
	rk818_gauge_update(&g, &s, &r);
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.soc_pct > 0, "non-consecutive dips do not count");
}

static void test_low_voltage_convergence(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s;
	struct cell c;
	int i, first = -1;

	/* Really at 6 %, counter believes 30 %. */
	cell_init(&c, DESIGN_UAH, 6);
	c.counter_uah = DESIGN_UAH * 0.30;
	for (i = 0; i < 60; i++) {
		s = cell_step(&c, -400000, 10, false, RK818_GAUGE_CHG_NONE);
		rk818_gauge_update(&g, &s, &r);
		apply(&c, &r);
		if (i == 0)
			first = r.soc_pct;
	}
	CHECK(first == 29 || first == 30, "starts from the counter, got %d", first);
	/* 10 minutes at up to 1 % per 20 s closes the gap down to the 5 % margin */
	CHECK(r.soc_pct <= (int)cell_soc(&c) + 6,
	      "converged towards the voltage: gauge %d, real %.1f", r.soc_pct, cell_soc(&c));
	CHECK(r.soc_pct >= (int)cell_soc(&c), "does not undershoot the real charge");
}

/*
 * One day in the life of the battery: use it down to @to_pct, let it rest
 * (phone suspended overnight), then charge until the charger terminates.
 * Returns the capacity the estimator believes in afterwards.
 */
static int charge_cycle(struct rk818_gauge *g, struct cell *c, double to_pct)
{
	struct rk818_gauge_result r = { 0 };
	struct rk818_gauge_sample s;
	int i;

	for (i = 0; i < 20000 && cell_soc(c) > to_pct; i++) {
		s = cell_step(c, -600000, 10, false, RK818_GAUGE_CHG_NONE);
		rk818_gauge_update(g, &s, &r);
		apply(c, &r);
	}

	s = cell_step(c, 0, 3600, false, RK818_GAUGE_CHG_NONE);
	s.relax_uv = s.vbat_uv;
	rk818_gauge_update(g, &s, &r);
	apply(c, &r);

	for (i = 0; i < 5000 && c->q_uah < c->true_cap_uah; i++) {
		s = cell_step(c, 1200000, 10, true, RK818_GAUGE_CHG_FAST);
		rk818_gauge_update(g, &s, &r);
		apply(c, &r);
	}
	s = cell_step(c, 0, 5, true, RK818_GAUGE_CHG_DONE);
	rk818_gauge_update(g, &s, &r);
	apply(c, &r);
	return r.charge_full_uah;
}

static void test_capacity_learning(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct cell c;
	int fcc = 0, prev = DESIGN_UAH, i;

	/* An aged battery that only holds 2400 mAh of the 3000 mAh design. */
	cell_init(&c, 2400000, 100);
	for (i = 0; i < 12; i++) {
		fcc = charge_cycle(&g, &c, 12);
		CHECK(abs(fcc - prev) <= DESIGN_UAH * 3 / 100 + 1,
		      "cycle %d changes capacity by at most 3 %% of design", i);
		prev = fcc;
	}
	CHECK(abs(fcc - 2400000) < 2400000 * 6 / 100,
	      "learned capacity converges on the real one, got %d uAh", fcc);

	/* Starting from a high charge gives no usable measurement. */
	g = new_gauge(0);
	cell_init(&c, 2400000, 100);
	fcc = charge_cycle(&g, &c, 80);
	CHECK(fcc == DESIGN_UAH, "no learning from an 80 %% start, got %d", fcc);
}

static void test_capacity_bounds(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct cell c;
	int fcc = 0, i;

	/* A battery (or a broken measurement) at 30 % of design. */
	cell_init(&c, 900000, 100);
	for (i = 0; i < 40; i++)
		fcc = charge_cycle(&g, &c, 12);
	CHECK(fcc >= DESIGN_UAH / 2, "capacity never drops below 50 %% of design, got %d", fcc);
}

static void test_smoothing(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s = { 0 };

	s.counter_uah = DESIGN_UAH * 60 / 100;
	s.vbat_uv = 3896000;
	s.ibat_ua = -300000;
	s.dt_s = 5;
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.soc_pct == 60, "first sample is taken as is");

	s.counter_uah = DESIGN_UAH * 50 / 100;
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.soc_pct == 59, "a jump is spread out, 1 %% per sample, got %d", r.soc_pct);

	s.dt_s = 2 * 3600;	/* back from a long suspend */
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.soc_pct == 50, "after a long sleep the display catches up, got %d", r.soc_pct);
}

static void test_drain_hysteresis(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s = { 0 };
	int i;

	s.counter_uah = DESIGN_UAH / 2;
	s.vbat_uv = 3900000;
	s.usb_present = true;
	s.chg = RK818_GAUGE_CHG_FAST;
	s.dt_s = 5;

	s.ibat_ua = -500000;	/* one burst: phone briefly outdraws the charger */
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.status == RK818_GAUGE_STATUS_CHARGING, "a single dip stays Charging");

	for (i = 0; i < 3; i++)
		rk818_gauge_update(&g, &s, &r);
	CHECK(r.status == RK818_GAUGE_STATUS_DISCHARGING, "sustained drain flips to Discharging");

	s.ibat_ua = 800000;
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.status == RK818_GAUGE_STATUS_DISCHARGING, "needs three good samples to flip back");
	rk818_gauge_update(&g, &s, &r);
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.status == RK818_GAUGE_STATUS_CHARGING, "back to Charging");

	s.usb_present = false;
	s.chg = RK818_GAUGE_CHG_NONE;
	s.ibat_ua = -10000;
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.status == RK818_GAUGE_STATUS_DISCHARGING, "unplugged is always Discharging");
}

static void test_counter_bounds(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r;
	struct rk818_gauge_sample s = { 0 };

	s.vbat_uv = 3800000;
	s.dt_s = 5;
	s.counter_uah = -50000;
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.set_counter && r.charge_now_uah == 0, "negative counter clamped to 0");

	g = new_gauge(0);
	s.counter_uah = DESIGN_UAH + 400000;
	rk818_gauge_update(&g, &s, &r);
	CHECK(r.set_counter && r.charge_now_uah == DESIGN_UAH, "counter above full clamped");
	CHECK(r.soc_pct == 100, "reports 100 %%");
}

/* Drifting counter over many days: anchors must keep the error bounded. */
static void test_long_run_with_drift(void)
{
	struct rk818_gauge g = new_gauge(0);
	struct rk818_gauge_result r = { 0 };
	struct rk818_gauge_sample s;
	struct cell c;
	int worst = 0, day, i;

	cell_init(&c, 2800000, 100);
	c.counter_gain = 1.04;	/* counts 4 % too much in both directions */

	for (day = 0; day < 10; day++) {
		/* day: 6 h of use */
		for (i = 0; i < 2160 && cell_soc(&c) > 15.0; i++) {
			s = cell_step(&c, -350000, 10, false, RK818_GAUGE_CHG_NONE);
			rk818_gauge_update(&g, &s, &r);
			apply(&c, &r);
		}
		/* night: 7 h suspended at 25 mA, PMIC captures a rested voltage */
		s = cell_step(&c, -25000, 7 * 3600, false, RK818_GAUGE_CHG_NONE);
		s.relax_uv = s.vbat_uv;
		rk818_gauge_update(&g, &s, &r);
		apply(&c, &r);
		/* morning: charge to full */
		for (i = 0; i < 5000 && c.q_uah < c.true_cap_uah; i++) {
			s = cell_step(&c, 1200000, 10, true, RK818_GAUGE_CHG_FAST);
			rk818_gauge_update(&g, &s, &r);
			apply(&c, &r);
		}
		s = cell_step(&c, 0, 5, true, RK818_GAUGE_CHG_DONE);
		rk818_gauge_update(&g, &s, &r);
		apply(&c, &r);
		CHECK(r.soc_pct == 100, "day %d ends at 100 %%", day);

		/* check the error half way through the next day's discharge */
		for (i = 0; i < 1000; i++) {
			int diff;

			s = cell_step(&c, -350000, 10, false, RK818_GAUGE_CHG_NONE);
			rk818_gauge_update(&g, &s, &r);
			apply(&c, &r);
			diff = abs(r.soc_pct - (int)(cell_soc(&c) + 0.5));
			if (day >= 4 && diff > worst)
				worst = diff;
		}
	}
	CHECK(worst <= 4, "error stays within 4 %% once capacity is learned, worst %d", worst);
	CHECK(abs(r.charge_full_uah - 2800000) < 2800000 * 8 / 100,
	      "capacity estimate near the real 2800 mAh, got %d", r.charge_full_uah);
}

int main(void)
{
	static const struct {
		const char *name;
		void (*fn)(void);
	} tests[] = {
		{ "ocv lookup", test_ocv_lookup },
		{ "init validation", test_init_validation },
		{ "discharge tracks charge", test_discharge_tracks_charge },
		{ "done then drain on USB", test_done_then_drain_on_usb },
		{ "done at low voltage is not full", test_done_at_low_voltage_is_not_full },
		{ "rest anchor", test_rest_anchor },
		{ "empty anchor", test_empty_anchor },
		{ "low-voltage convergence", test_low_voltage_convergence },
		{ "capacity learning", test_capacity_learning },
		{ "capacity bounds", test_capacity_bounds },
		{ "smoothing", test_smoothing },
		{ "drain hysteresis", test_drain_hysteresis },
		{ "counter bounds", test_counter_bounds },
		{ "ten days with a drifting counter", test_long_run_with_drift },
	};
	unsigned int i;

	for (i = 0; i < sizeof(tests) / sizeof(tests[0]); i++) {
		int before = failures;

		tests[i].fn();
		printf("%s %s\n", failures == before ? "ok  " : "FAIL", tests[i].name);
	}
	printf("\n%d checks, %d failed\n", checks, failures);
	return failures ? 1 : 0;
}
