// SPDX-License-Identifier: GPL-2.0-only
/*
 * RK818 charger and fuel gauge driver
 *
 * Replaces rk818_battery.c (Rockchip vendor fuel gauge) and rk818_charger.c.
 * This file owns the hardware: calibration, the charger registers, the
 * interrupts and the power-supply interface. Turning measurements into a
 * state of charge is done in rk818_gauge.c, which has no hardware access.
 *
 * Hardware notes come from the vendor driver and from Ondrej Jirman's
 * register documentation in the Mobian kernel tree.
 */

#include <linux/debugfs.h>
#include <linux/delay.h>
#include <linux/interrupt.h>
#include <linux/ktime.h>
#include <linux/math64.h>
#include <linux/mfd/rk808.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/pm_wakeup.h>
#include <linux/power_supply.h>
#include <linux/regmap.h>
#include <linux/seq_file.h>
#include <linux/unaligned.h>
#include <linux/workqueue.h>

#include "rk818_gauge.h"

/* RK818_SUP_STS_REG */
#define SUP_BAT_EXS		BIT(7)
#define SUP_CHG_STS_MASK	GENMASK(6, 4)
#define SUP_CHG_STS_SHIFT	4
#define SUP_USB_VLIM_EN		BIT(3)
#define SUP_USB_ILIM_EN		BIT(2)
#define SUP_USB_EXS		BIT(1)
#define SUP_USB_EFF		BIT(0)

enum {
	CHG_STS_OFF,
	CHG_STS_DEAD,
	CHG_STS_TRICKLE,
	CHG_STS_CC_CV,
	CHG_STS_FINISH,
	CHG_STS_USB_OV,
	CHG_STS_BAT_TEMP,
	CHG_STS_TIMER,
};

/* RK818_USB_CTRL_REG */
#define USB_ILIM_MASK		GENMASK(3, 0)
#define USB_VLIM_MASK		GENMASK(6, 4)
#define USB_VLIM_SHIFT		4

/* RK818_CHRG_CTRL_REG1 */
#define CHRG_EN			BIT(7)
#define CHRG_VOL_MASK		GENMASK(6, 4)
#define CHRG_VOL_SHIFT		4
#define CHRG_CUR_MASK		GENMASK(3, 0)

/* RK818_CHRG_CTRL_REG2 */
#define CHRG_TERM_CUR_MASK	GENMASK(7, 6)
#define CHRG_TERM_CUR_SHIFT	6

/* RK818_CHRG_CTRL_REG3 */
#define CHRG_TERM_DIGITAL	BIT(5)

/* RK818_TS_CTRL_REG */
#define TS_GG_EN		BIT(7)

/* RK818_GGCON_REG */
#define GGCON_ADC_CUR_MODE	BIT(1)

/* RK818_GGSTS_REG */
#define GGSTS_BAT_CON		BIT(4)
#define GGSTS_RELAX_VOL1_UPD	BIT(3)
#define GGSTS_RELAX_VOL2_UPD	BIT(2)

/*
 * The chip is specified for a 20 mOhm current sense resistor. With that
 * resistor one ADC count is 1.506 mA and the coulomb counter advances by
 * 2390 counts per mAh. Other resistors scale both, and also the charger's
 * current settings, which regulate the voltage across the same resistor.
 */
#define RSENSE_REF_UOHM		20000
#define CUR_LSB_UA_REF		1506
#define CNT_PER_MAH_REF		2390

/* Two-point voltage calibration: VCALIB0 is the code at 3.0 V, VCALIB1 at 4.2 V. */
#define VCALIB_LO_UV		3000000
#define VCALIB_SPAN_UV		1200000
#define VCALIB_SPAN_MIN		600
#define VCALIB_SPAN_MAX		2000
#define ADC_NOMINAL_LSB_UV	1074	/* ~4.4 V full scale, used if calibration is bad */

/*
 * Current offset: CAL_OFFSET = IOFFSET + POFFSET. IOFFSET is measured by the
 * chip itself; POFFSET is the board's residual, a small signed number kept in
 * an 8-bit scratch register.
 *
 * The vendor driver stores a negative residual (-10 to -19 was measured on a
 * PinePhone Pro, 2026-12-06) but reads the register back as unsigned, so its
 * periodic recalculation applies +241 to +246 instead. Every current reading
 * is then 256 steps (0.77 A with a 10 mOhm sense resistor) too negative. The
 * register is read as signed here, which also makes a value left behind by
 * the vendor driver correct. Other values seen: +23 (O. Jirman's board).
 */
#define POFFSET_DEFAULT		0	/* until calibrate_zero has been run */
#define POFFSET_MAX		64	/* plausible magnitude of the residual */
#define COFFSET_MIN		0x780
#define COFFSET_MAX		0x980

#define RELAX_THRESHOLD_UA	80000	/* below this the battery counts as resting */
#define PWROFF_REST_MIN		30	/* minutes off before the power-on voltage is trusted */

#define DEFAULT_CV_UV		4300000
#define FULL_MARGIN_UV		100000
#define VB_LOW_REARM_UV		3550000

#define POLL_MS			10000
#define POLL_USB_MS		5000
#define STALE_NS		(1 * NSEC_PER_SEC)
#define RECHARGE_KICK_S		600

static const int rk818_ilim_ua[] = {
	450000, 80000, 850000, 1000000, 1250000, 1500000,
	1750000, 2000000, 2250000, 2500000, 2750000, 3000000,
};

/* Nominal charge currents for a 20 mOhm sense resistor. */
static const int rk818_chg_cur_ua[] = {
	1000000, 1200000, 1400000, 1600000, 1800000, 2000000,
	2250000, 2400000, 2600000, 2800000, 3000000,
};

struct rk818_power {
	struct device *dev;
	struct regmap *regmap;
	struct rk808 *rk808;
	struct power_supply *bat_psy;
	struct power_supply *usb_psy;
	struct power_supply_battery_info *info;
	struct delayed_work work;
	struct dentry *debugfs;
	struct mutex lock;	/* protects everything below and register sequences */

	/* calibration */
	u32 rsense_uohm;
	u32 vcalib0;
	u32 vcalib_span;	/* 0 if the stored calibration is unusable */
	bool chg_scaled;	/* charger currents scale with the sense resistor */

	/* estimator */
	struct rk818_gauge gauge;
	struct rk818_gauge_ocv_point *ocv;
	struct rk818_gauge_result res;
	bool ready;

	/* last sample */
	s32 vbat_uv;
	s32 ibat_ua;
	u8 sup_sts;
	u64 sample_ns;
	time64_t sample_s;
	s32 boot_relax_uv;	/* power-on voltage to use as the first rest anchor */

	/* persisted values, to avoid rewriting the scratch registers */
	int saved_cap_mah;
	int saved_soc;

	bool apply_ilim;
	bool vb_low_masked;
	int vb_low_irq;
	time64_t last_kick_s;
	int last_status;
};

/* ------------------------------------------------------------ register I/O */

static int rk818_read8(struct rk818_power *pwr, unsigned int reg)
{
	unsigned int val;
	int ret = regmap_read(pwr->regmap, reg, &val);

	return ret ? ret : (int)val;
}

/* 16-bit values are stored high byte first. */
static int rk818_read16(struct rk818_power *pwr, unsigned int regh)
{
	u8 buf[2];
	int ret = regmap_bulk_read(pwr->regmap, regh, buf, sizeof(buf));

	return ret ? ret : get_unaligned_be16(buf);
}

static int rk818_write16(struct rk818_power *pwr, unsigned int regh, u16 val)
{
	u8 buf[2];

	put_unaligned_be16(val, buf);
	return regmap_bulk_write(pwr->regmap, regh, buf, sizeof(buf));
}

static int rk818_read32(struct rk818_power *pwr, unsigned int reg3, u32 *val)
{
	u8 buf[4];
	int ret = regmap_bulk_read(pwr->regmap, reg3, buf, sizeof(buf));

	if (!ret)
		*val = get_unaligned_be32(buf);
	return ret;
}

static int rk818_write32(struct rk818_power *pwr, unsigned int reg3, u32 val)
{
	u8 buf[4];

	put_unaligned_be32(val, buf);
	return regmap_bulk_write(pwr->regmap, reg3, buf, sizeof(buf));
}

/* -------------------------------------------------------------- conversions */

static s32 rk818_code_to_uv(const struct rk818_power *pwr, u32 code)
{
	if (!pwr->vcalib_span)
		return code * ADC_NOMINAL_LSB_UV;

	return VCALIB_LO_UV +
	       (s32)div_s64((s64)((s32)code - (s32)pwr->vcalib0) * VCALIB_SPAN_UV,
			    pwr->vcalib_span);
}

static s32 rk818_cur_lsb_ua(const struct rk818_power *pwr)
{
	return CUR_LSB_UA_REF * RSENSE_REF_UOHM / pwr->rsense_uohm;
}

/* 12-bit two's complement, positive while charging. */
static s32 rk818_code_to_ua(const struct rk818_power *pwr, u32 code)
{
	s32 val = code & 0xfff;

	if (val & 0x800)
		val -= 0x1000;
	return val * rk818_cur_lsb_ua(pwr);
}

static s64 rk818_cnt_to_uah(const struct rk818_power *pwr, s32 raw)
{
	return div_s64((s64)raw * 1000 * RSENSE_REF_UOHM,
		       CNT_PER_MAH_REF * pwr->rsense_uohm);
}

static s32 rk818_uah_to_cnt(const struct rk818_power *pwr, s64 uah)
{
	return (s32)div_s64(uah * CNT_PER_MAH_REF * pwr->rsense_uohm,
			    1000 * RSENSE_REF_UOHM);
}

/*
 * Charger current settings. They are taken at their nominal value: on a
 * PinePhone Pro (10 mOhm sense resistor) setting 1, nominally 1.2 A, was
 * measured to deliver 0.6-0.9 A into the battery with a source that had
 * power to spare, so the settings do not double with the smaller resistor.
 * "rockchip,charge-current-scaled" restores the scaling for a board where
 * measurement shows otherwise.
 */
static int rk818_chg_scale(const struct rk818_power *pwr, int nominal_ua)
{
	if (!pwr->chg_scaled)
		return nominal_ua;
	return (int)div_u64((u64)nominal_ua * RSENSE_REF_UOHM, pwr->rsense_uohm);
}

/* ------------------------------------------------------------------ charger */

static int rk818_set_input_current(struct rk818_power *pwr, int ua)
{
	unsigned int code = 0;	/* 450 mA; the 80 mA setting cannot run the phone */
	int i;

	for (i = 2; i < ARRAY_SIZE(rk818_ilim_ua); i++) {
		if (ua >= rk818_ilim_ua[i])
			code = i;
	}

	dev_dbg(pwr->dev, "input current limit %d mA\n", rk818_ilim_ua[code] / 1000);
	return regmap_update_bits(pwr->regmap, RK818_USB_CTRL_REG, USB_ILIM_MASK, code);
}

static int rk818_get_input_current(struct rk818_power *pwr, int *ua)
{
	int ret = rk818_read8(pwr, RK818_USB_CTRL_REG);

	if (ret < 0)
		return ret;
	ret &= USB_ILIM_MASK;
	*ua = rk818_ilim_ua[min_t(int, ret, ARRAY_SIZE(rk818_ilim_ua) - 1)];
	return 0;
}

static int rk818_set_input_voltage(struct rk818_power *pwr, int uv)
{
	unsigned int code = clamp_t(int, (uv - 2780000) / 70000, 0, 7);

	return regmap_update_bits(pwr->regmap, RK818_USB_CTRL_REG, USB_VLIM_MASK,
				  code << USB_VLIM_SHIFT);
}

static int rk818_get_input_voltage(struct rk818_power *pwr, int *uv)
{
	int ret = rk818_read8(pwr, RK818_USB_CTRL_REG);

	if (ret < 0)
		return ret;
	*uv = 2780000 + ((ret & USB_VLIM_MASK) >> USB_VLIM_SHIFT) * 70000;
	return 0;
}

/* Highest setting that does not exceed @ua; the lowest one if none qualifies. */
static int rk818_set_charge_current(struct rk818_power *pwr, int ua)
{
	unsigned int code = 0;
	int i;

	for (i = 1; i < ARRAY_SIZE(rk818_chg_cur_ua); i++) {
		if (ua >= rk818_chg_scale(pwr, rk818_chg_cur_ua[i]))
			code = i;
	}

	return regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_CUR_MASK, code);
}

static int rk818_get_charge_current(struct rk818_power *pwr, int *ua)
{
	int ret = rk818_read8(pwr, RK818_CHRG_CTRL_REG1);

	if (ret < 0)
		return ret;
	ret = min_t(int, ret & CHRG_CUR_MASK, ARRAY_SIZE(rk818_chg_cur_ua) - 1);
	*ua = rk818_chg_scale(pwr, rk818_chg_cur_ua[ret]);
	return 0;
}

static int rk818_set_charge_voltage(struct rk818_power *pwr, int uv)
{
	unsigned int code = clamp_t(int, (uv - 4050000) / 50000, 0, 6);

	return regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_VOL_MASK,
				  code << CHRG_VOL_SHIFT);
}

static int rk818_get_charge_voltage(struct rk818_power *pwr, int *uv)
{
	int ret = rk818_read8(pwr, RK818_CHRG_CTRL_REG1);

	if (ret < 0)
		return ret;
	ret = min_t(int, (ret & CHRG_VOL_MASK) >> CHRG_VOL_SHIFT, 6);
	*uv = 4050000 + ret * 50000;
	return 0;
}

static int rk818_get_term_current(struct rk818_power *pwr, int *ua)
{
	int ret = rk818_read8(pwr, RK818_CHRG_CTRL_REG2);

	if (ret < 0)
		return ret;
	ret = (ret & CHRG_TERM_CUR_MASK) >> CHRG_TERM_CUR_SHIFT;
	*ua = rk818_chg_scale(pwr, 100000 + ret * 50000);
	return 0;
}

static int rk818_charger_init(struct rk818_power *pwr)
{
	struct power_supply_battery_info *info = pwr->info;
	int cv_uv = DEFAULT_CV_UV, cc_ua, term_code = 0, lowest, ret, i;

	if (info->constant_charge_voltage_max_uv > 0)
		cv_uv = min(cv_uv, info->constant_charge_voltage_max_uv);

	lowest = rk818_chg_scale(pwr, rk818_chg_cur_ua[0]);
	cc_ua = info->constant_charge_current_max_ua > 0 ?
		info->constant_charge_current_max_ua : lowest;
	if (cc_ua < lowest)
		dev_warn(pwr->dev,
			 "battery allows %d mA but the lowest charge setting is %d mA\n",
			 cc_ua / 1000, lowest / 1000);

	for (i = 1; i <= 3; i++) {
		if (info->charge_term_current_ua >=
		    rk818_chg_scale(pwr, 100000 + i * 50000))
			term_code = i;
	}

	/* Limit the input current, do not limit the input voltage. */
	ret = regmap_update_bits(pwr->regmap, RK818_SUP_STS_REG,
				 SUP_USB_ILIM_EN | SUP_USB_VLIM_EN, SUP_USB_ILIM_EN);
	if (ret)
		return ret;

	/* The chip's analog comparator ends the charge at the termination current. */
	ret = regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG3,
				 CHRG_TERM_DIGITAL, 0);
	if (ret)
		return ret;

	ret = regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG2,
				 CHRG_TERM_CUR_MASK, term_code << CHRG_TERM_CUR_SHIFT);
	if (ret)
		return ret;

	ret = rk818_set_charge_voltage(pwr, cv_uv);
	if (ret)
		return ret;

	ret = rk818_set_charge_current(pwr, cc_ua);
	if (ret)
		return ret;

	return regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_EN, CHRG_EN);
}

/* -------------------------------------------------------------- fuel gauge */

static int rk818_read_counter(struct rk818_power *pwr, s64 *uah)
{
	u32 a, b;
	int ret, tries = 3;

	/* The four bytes are not latched together: read until two reads agree. */
	do {
		ret = rk818_read32(pwr, RK818_GASCNT3_REG, &a);
		if (ret)
			return ret;
		ret = rk818_read32(pwr, RK818_GASCNT3_REG, &b);
		if (ret)
			return ret;
	} while (a != b && --tries);

	*uah = rk818_cnt_to_uah(pwr, (s32)b);
	return 0;
}

static int rk818_write_counter(struct rk818_power *pwr, s64 uah)
{
	return rk818_write32(pwr, RK818_GASCNT_CAL_REG3,
			     (u32)rk818_uah_to_cnt(pwr, uah));
}

static int rk818_read_vi(struct rk818_power *pwr)
{
	int vol, cur;

	vol = rk818_read16(pwr, RK818_BAT_VOL_REGH);
	if (vol < 0)
		return vol;
	cur = rk818_read16(pwr, RK818_BAT_CUR_AVG_REGH);
	if (cur < 0)
		return cur;

	pwr->vbat_uv = rk818_code_to_uv(pwr, vol);
	pwr->ibat_ua = rk818_code_to_ua(pwr, cur);
	pwr->sample_ns = ktime_get_boottime_ns();
	return 0;
}

/* A rested voltage captured by the chip since we last looked, or 0. */
static s32 rk818_take_relax_voltage(struct rk818_power *pwr)
{
	int sts, code;

	sts = rk818_read8(pwr, RK818_GGSTS_REG);
	if (sts < 0 || !(sts & GGSTS_RELAX_VOL1_UPD))
		return 0;

	code = rk818_read16(pwr, RK818_RELAX_VOL1_REGH);
	regmap_write(pwr->regmap, RK818_GGSTS_REG,
		     sts & ~(GGSTS_RELAX_VOL1_UPD | GGSTS_RELAX_VOL2_UPD));
	if (code <= 0)
		return 0;
	return rk818_code_to_uv(pwr, code);
}

static enum rk818_gauge_chg rk818_chg_state(u8 sup_sts)
{
	switch ((sup_sts & SUP_CHG_STS_MASK) >> SUP_CHG_STS_SHIFT) {
	case CHG_STS_DEAD:
	case CHG_STS_TRICKLE:
		return RK818_GAUGE_CHG_PRECHARGE;
	case CHG_STS_CC_CV:
		return RK818_GAUGE_CHG_FAST;
	case CHG_STS_FINISH:
		return RK818_GAUGE_CHG_DONE;
	case CHG_STS_USB_OV:
	case CHG_STS_BAT_TEMP:
	case CHG_STS_TIMER:
		return RK818_GAUGE_CHG_FAULT;
	default:
		return RK818_GAUGE_CHG_NONE;
	}
}

/* Keep the vendor driver's scratch registers current so either kernel boots. */
static void rk818_persist(struct rk818_power *pwr)
{
	int cap_mah = (int)div_s64(pwr->res.charge_now_uah, 1000);

	if (cap_mah != pwr->saved_cap_mah &&
	    !rk818_write32(pwr, RK818_REMAIN_CAP_REG3, cap_mah))
		pwr->saved_cap_mah = cap_mah;

	if (pwr->res.soc_pct != pwr->saved_soc &&
	    !regmap_write(pwr->regmap, RK818_SOC_REG, pwr->res.soc_pct))
		pwr->saved_soc = pwr->res.soc_pct;

	if (pwr->res.fcc_changed)
		rk818_write32(pwr, RK818_NEW_FCC_REG3, pwr->res.charge_full_uah / 1000);
}

/*
 * Some time after the charger terminates, the battery has drained but the
 * charger still reports "finished". Toggling the enable bit starts a new
 * charge cycle.
 */
static void rk818_kick_charger(struct rk818_power *pwr, time64_t now_s)
{
	int ctrl = rk818_read8(pwr, RK818_CHRG_CTRL_REG1);

	if (ctrl < 0 || !(ctrl & CHRG_EN))
		return;
	if (pwr->last_kick_s && now_s - pwr->last_kick_s < RECHARGE_KICK_S)
		return;

	pwr->last_kick_s = now_s;
	dev_dbg(pwr->dev, "restarting charge at %d %%\n", pwr->res.soc_pct);
	regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_EN, 0);
	usleep_range(20000, 30000);
	regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_EN, CHRG_EN);
}

/* Take one sample and run the estimator. Called with the lock held. */
static int rk818_power_update(struct rk818_power *pwr)
{
	struct rk818_gauge_sample s = { };
	time64_t now_s = ktime_get_boottime_seconds();
	int old_soc = pwr->res.soc_pct;
	int ret;

	ret = rk818_read8(pwr, RK818_SUP_STS_REG);
	if (ret < 0)
		return ret;
	pwr->sup_sts = ret;

	ret = rk818_read_vi(pwr);
	if (ret)
		return ret;

	ret = rk818_read_counter(pwr, &s.counter_uah);
	if (ret)
		return ret;

	s.vbat_uv = pwr->vbat_uv;
	s.ibat_ua = pwr->ibat_ua;
	s.usb_present = pwr->sup_sts & SUP_USB_EXS;
	s.chg = rk818_chg_state(pwr->sup_sts);
	s.dt_s = pwr->sample_s ? (u32)clamp_t(time64_t, now_s - pwr->sample_s, 0, U32_MAX) : 0;
	s.relax_uv = rk818_take_relax_voltage(pwr);
	if (pwr->boot_relax_uv)
		s.relax_uv = pwr->boot_relax_uv;
	else if (s.chg == RK818_GAUGE_CHG_FAST || s.chg == RK818_GAUGE_CHG_PRECHARGE)
		s.relax_uv = 0;	/* not at rest while the charger pushes current */
	pwr->boot_relax_uv = 0;
	pwr->sample_s = now_s;

	rk818_gauge_update(&pwr->gauge, &s, &pwr->res);

	if (pwr->res.set_counter)
		rk818_write_counter(pwr, pwr->res.charge_now_uah);
	rk818_persist(pwr);
	if (pwr->res.want_recharge)
		rk818_kick_charger(pwr, now_s);

	if (pwr->vb_low_masked &&
	    (s.usb_present || s.vbat_uv > VB_LOW_REARM_UV)) {
		pwr->vb_low_masked = false;
		enable_irq(pwr->vb_low_irq);
	}

	if (pwr->ready && (pwr->res.soc_pct != old_soc ||
			   (int)pwr->res.status != pwr->last_status))
		power_supply_changed(pwr->bat_psy);
	pwr->last_status = pwr->res.status;
	return 0;
}

static void rk818_power_work(struct work_struct *work)
{
	struct rk818_power *pwr =
		container_of(work, struct rk818_power, work.work);
	bool usb;
	int ret;

	mutex_lock(&pwr->lock);
	if (!pwr->ready) {
		/* A supplier event arrived during probe; probe queues us later. */
		mutex_unlock(&pwr->lock);
		return;
	}
	ret = rk818_power_update(pwr);
	usb = pwr->sup_sts & SUP_USB_EXS;
	mutex_unlock(&pwr->lock);

	if (ret)
		dev_err_ratelimited(pwr->dev, "sampling failed: %d\n", ret);

	mod_delayed_work(system_freezable_wq, &pwr->work,
			 msecs_to_jiffies(usb ? POLL_USB_MS : POLL_MS));
}

/* The board's residual current offset, sign-extended from its register. */
static int rk818_read_poffset(struct rk818_power *pwr, int *poffset)
{
	int ret = rk818_read8(pwr, RK818_POFFSET_REG);

	if (ret < 0)
		return ret;
	*poffset = (s8)ret;
	return 0;
}

static void rk818_calibration_init(struct rk818_power *pwr)
{
	int vcalib0 = rk818_read16(pwr, RK818_VCALIB0_REGH);
	int vcalib1 = rk818_read16(pwr, RK818_VCALIB1_REGH);
	int ioffset = rk818_read16(pwr, RK818_IOFFSET_REGH);
	int poffset, coffset;

	if (vcalib0 > 0 && vcalib1 - vcalib0 >= VCALIB_SPAN_MIN &&
	    vcalib1 - vcalib0 <= VCALIB_SPAN_MAX) {
		pwr->vcalib0 = vcalib0;
		pwr->vcalib_span = vcalib1 - vcalib0;
	} else {
		dev_warn(pwr->dev, "bad voltage calibration (%d, %d), using nominal scale\n",
			 vcalib0, vcalib1);
	}

	if (ioffset < 0 || rk818_read_poffset(pwr, &poffset))
		return;

	if (abs(poffset) > POFFSET_MAX) {
		dev_warn(pwr->dev, "implausible stored current offset %d, using %d\n",
			 poffset, POFFSET_DEFAULT);
		poffset = POFFSET_DEFAULT;
		regmap_write(pwr->regmap, RK818_POFFSET_REG, (u8)poffset);
	}

	coffset = ioffset + poffset;
	if (coffset >= COFFSET_MIN && coffset <= COFFSET_MAX)
		rk818_write16(pwr, RK818_CAL_OFFSET_REGH, coffset);
	else
		dev_warn(pwr->dev, "current offset %#x out of range, left unchanged\n",
			 coffset);
}

static int rk818_gauge_hw_init(struct rk818_power *pwr)
{
	u16 thres = RELAX_THRESHOLD_UA / rk818_cur_lsb_ua(pwr);
	int ret;

	ret = regmap_update_bits(pwr->regmap, RK818_TS_CTRL_REG, TS_GG_EN, TS_GG_EN);
	if (ret)
		return ret;

	/* The coulomb counter needs the ADC in current mode. */
	ret = regmap_update_bits(pwr->regmap, RK818_GGCON_REG,
				 GGCON_ADC_CUR_MODE, GGCON_ADC_CUR_MODE);
	if (ret)
		return ret;

	rk818_calibration_init(pwr);

	ret = rk818_write16(pwr, RK818_RELAX_ENTRY_THRES_REGH, thres);
	if (ret)
		return ret;
	ret = rk818_write16(pwr, RK818_RELAX_EXIT_THRES_REGH, thres);
	if (ret)
		return ret;
	ret = regmap_update_bits(pwr->regmap, RK818_GGSTS_REG,
				 GGSTS_RELAX_VOL1_UPD | GGSTS_RELAX_VOL2_UPD, 0);
	if (ret)
		return ret;

	/* Interrupt, rather than cut the power, when the battery reaches 3.4 V. */
	return regmap_update_bits(pwr->regmap, RK818_VB_MON_REG,
				  VBAT_LOW_VOL_MASK | VBAT_LOW_ACT_MASK,
				  RK808_VBAT_LOW_3V4 | EN_VBAT_LOW_IRQ);
}

/* Minutes the phone was powered off, or 0 if it was only rebooted. */
static int rk818_poweroff_minutes(struct rk818_power *pwr)
{
	int cur = rk818_read8(pwr, RK818_NON_ACT_TIMER_CNT_REG);
	int last = rk818_read8(pwr, RK818_NON_ACT_TIMER_CNT_SAVE_REG);

	if (cur < 0 || last < 0)
		return 0;
	regmap_write(pwr->regmap, RK818_NON_ACT_TIMER_CNT_SAVE_REG, cur);
	return cur != last ? cur : 0;
}

/* Decide what the battery holds at start-up. */
static int rk818_gauge_start(struct rk818_power *pwr)
{
	struct power_supply_battery_info *info = pwr->info;
	struct rk818_gauge_config cfg = { };
	int ggsts, ocv_code, off_min, ret, i, cv_uv;
	s32 pwron_uv, fcc_uah = 0;
	u32 fcc_mah;
	s64 counter;
	bool pwron_ok;

	cfg.ocv_len = info->ocv_table_size[0];
	if (cfg.ocv_len < 2 || !info->ocv_table[0])
		return dev_err_probe(pwr->dev, -EINVAL,
				     "battery has no ocv-capacity-table-0\n");

	pwr->ocv = devm_kcalloc(pwr->dev, cfg.ocv_len, sizeof(*pwr->ocv), GFP_KERNEL);
	if (!pwr->ocv)
		return -ENOMEM;
	for (i = 0; i < cfg.ocv_len; i++) {
		pwr->ocv[i].ocv_uv = info->ocv_table[0][i].ocv;
		pwr->ocv[i].soc_pct = info->ocv_table[0][i].capacity;
	}

	ret = rk818_get_charge_voltage(pwr, &cv_uv);
	if (ret)
		return ret;

	cfg.ocv = pwr->ocv;
	cfg.design_uah = info->charge_full_design_uah;
	cfg.r_int_uohm = max(info->factory_internal_resistance_uohm, 0);
	cfg.v_empty_uv = info->voltage_min_design_uv;
	cfg.v_full_uv = cv_uv - FULL_MARGIN_UV;

	if (!rk818_read32(pwr, RK818_NEW_FCC_REG3, &fcc_mah) && fcc_mah < 100000)
		fcc_uah = fcc_mah * 1000;

	ret = rk818_gauge_init(&pwr->gauge, &cfg, fcc_uah);
	if (ret)
		return dev_err_probe(pwr->dev, ret, "unusable battery description\n");
	if (pwr->gauge.fcc_uah != fcc_uah)
		rk818_write32(pwr, RK818_NEW_FCC_REG3, pwr->gauge.fcc_uah / 1000);

	ret = rk818_read_vi(pwr);
	if (ret)
		return ret;
	ret = rk818_read_counter(pwr, &counter);
	if (ret)
		return ret;

	ggsts = rk818_read8(pwr, RK818_GGSTS_REG);
	if (ggsts < 0)
		return ggsts;
	ocv_code = rk818_read16(pwr, RK818_BAT_OCV_REGH);
	pwron_uv = ocv_code > 0 ? rk818_code_to_uv(pwr, ocv_code) : 0;
	pwron_ok = pwron_uv > 3000000 && pwron_uv < 4450000;
	off_min = rk818_poweroff_minutes(pwr);

	if ((ggsts & GGSTS_BAT_CON) || counter < 0 ||
	    counter > (s64)pwr->gauge.fcc_uah * 105 / 100) {
		/* New battery or a lost counter: start from the voltage. */
		s32 uv = pwron_ok ? pwron_uv :
			 pwr->vbat_uv - (s32)div_s64((s64)pwr->ibat_ua * cfg.r_int_uohm,
						     1000000);
		s64 uah = rk818_gauge_ocv_to_uah(&pwr->gauge, uv);

		dev_info(pwr->dev, "counter reset from %d mV: %lld mAh\n",
			 uv / 1000, div_s64(uah, 1000));
		ret = rk818_write_counter(pwr, uah);
		if (ret)
			return ret;
		regmap_write(pwr->regmap, RK818_GGSTS_REG, ggsts & ~GGSTS_BAT_CON);
	} else if (off_min >= PWROFF_REST_MIN && pwron_ok) {
		pwr->boot_relax_uv = pwron_uv;
	}

	pwr->saved_cap_mah = -1;
	pwr->saved_soc = -1;
	pwr->last_status = -1;
	return 0;
}

/* ------------------------------------------------------------ power supply */

static void rk818_refresh_if_stale(struct rk818_power *pwr)
{
	if (ktime_get_boottime_ns() - pwr->sample_ns > STALE_NS)
		rk818_read_vi(pwr);
}

static int rk818_health(struct rk818_power *pwr)
{
	switch ((pwr->sup_sts & SUP_CHG_STS_MASK) >> SUP_CHG_STS_SHIFT) {
	case CHG_STS_USB_OV:
		return POWER_SUPPLY_HEALTH_OVERVOLTAGE;
	case CHG_STS_BAT_TEMP:
		return POWER_SUPPLY_HEALTH_OVERHEAT;
	case CHG_STS_TIMER:
		return POWER_SUPPLY_HEALTH_SAFETY_TIMER_EXPIRE;
	default:
		return POWER_SUPPLY_HEALTH_GOOD;
	}
}

static int rk818_bat_get_property(struct power_supply *psy,
				  enum power_supply_property psp,
				  union power_supply_propval *val)
{
	static const int status_map[] = {
		[RK818_GAUGE_STATUS_DISCHARGING] = POWER_SUPPLY_STATUS_DISCHARGING,
		[RK818_GAUGE_STATUS_CHARGING] = POWER_SUPPLY_STATUS_CHARGING,
		[RK818_GAUGE_STATUS_NOT_CHARGING] = POWER_SUPPLY_STATUS_NOT_CHARGING,
		[RK818_GAUGE_STATUS_FULL] = POWER_SUPPLY_STATUS_FULL,
	};
	static const int level_map[] = {
		[RK818_GAUGE_LEVEL_CRITICAL] = POWER_SUPPLY_CAPACITY_LEVEL_CRITICAL,
		[RK818_GAUGE_LEVEL_LOW] = POWER_SUPPLY_CAPACITY_LEVEL_LOW,
		[RK818_GAUGE_LEVEL_NORMAL] = POWER_SUPPLY_CAPACITY_LEVEL_NORMAL,
		[RK818_GAUGE_LEVEL_FULL] = POWER_SUPPLY_CAPACITY_LEVEL_FULL,
	};
	struct rk818_power *pwr = power_supply_get_drvdata(psy);
	int ret = 0;

	guard(mutex)(&pwr->lock);

	if (!pwr->ready)
		return -ENODATA;

	switch (psp) {
	case POWER_SUPPLY_PROP_STATUS:
		val->intval = status_map[pwr->res.status];
		break;
	case POWER_SUPPLY_PROP_HEALTH:
		val->intval = rk818_health(pwr);
		break;
	case POWER_SUPPLY_PROP_PRESENT:
		val->intval = !!(pwr->sup_sts & SUP_BAT_EXS);
		break;
	case POWER_SUPPLY_PROP_TECHNOLOGY:
		val->intval = POWER_SUPPLY_TECHNOLOGY_LIPO;
		break;
	case POWER_SUPPLY_PROP_CAPACITY:
		val->intval = pwr->res.soc_pct;
		break;
	case POWER_SUPPLY_PROP_CAPACITY_LEVEL:
		val->intval = level_map[pwr->res.level];
		break;
	case POWER_SUPPLY_PROP_VOLTAGE_NOW:
		rk818_refresh_if_stale(pwr);
		val->intval = pwr->vbat_uv;
		break;
	case POWER_SUPPLY_PROP_VOLTAGE_OCV:
		val->intval = pwr->res.ocv_uv;
		break;
	case POWER_SUPPLY_PROP_CURRENT_NOW:
		rk818_refresh_if_stale(pwr);
		val->intval = pwr->ibat_ua;
		break;
	case POWER_SUPPLY_PROP_CHARGE_NOW:
		val->intval = (int)pwr->res.charge_now_uah;
		break;
	case POWER_SUPPLY_PROP_CHARGE_FULL:
		val->intval = pwr->res.charge_full_uah;
		break;
	case POWER_SUPPLY_PROP_CHARGE_FULL_DESIGN:
		val->intval = pwr->info->charge_full_design_uah;
		break;
	case POWER_SUPPLY_PROP_ENERGY_FULL_DESIGN:
		val->intval = pwr->info->energy_full_design_uwh;
		break;
	case POWER_SUPPLY_PROP_VOLTAGE_MIN_DESIGN:
		val->intval = pwr->info->voltage_min_design_uv;
		break;
	case POWER_SUPPLY_PROP_VOLTAGE_MAX_DESIGN:
		val->intval = pwr->info->voltage_max_design_uv;
		break;
	case POWER_SUPPLY_PROP_CHARGE_TYPE:
		switch (rk818_chg_state(pwr->sup_sts)) {
		case RK818_GAUGE_CHG_PRECHARGE:
			val->intval = POWER_SUPPLY_CHARGE_TYPE_TRICKLE;
			break;
		case RK818_GAUGE_CHG_FAST:
			val->intval = POWER_SUPPLY_CHARGE_TYPE_FAST;
			break;
		default:
			val->intval = POWER_SUPPLY_CHARGE_TYPE_NONE;
			break;
		}
		break;
	case POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR:
		ret = rk818_read8(pwr, RK818_CHRG_CTRL_REG1);
		if (ret < 0)
			return ret;
		val->intval = (ret & CHRG_EN) ?
			POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO :
			POWER_SUPPLY_CHARGE_BEHAVIOUR_INHIBIT_CHARGE;
		ret = 0;
		break;
	case POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT:
		ret = rk818_get_charge_current(pwr, &val->intval);
		break;
	case POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT_MAX:
		val->intval = max(pwr->info->constant_charge_current_max_ua,
				  rk818_chg_scale(pwr, rk818_chg_cur_ua[0]));
		break;
	case POWER_SUPPLY_PROP_CONSTANT_CHARGE_VOLTAGE:
		ret = rk818_get_charge_voltage(pwr, &val->intval);
		break;
	case POWER_SUPPLY_PROP_CONSTANT_CHARGE_VOLTAGE_MAX:
		val->intval = pwr->info->constant_charge_voltage_max_uv;
		break;
	case POWER_SUPPLY_PROP_CHARGE_TERM_CURRENT:
		ret = rk818_get_term_current(pwr, &val->intval);
		break;
	default:
		return -EINVAL;
	}

	return ret;
}

static int rk818_bat_set_property(struct power_supply *psy,
				  enum power_supply_property psp,
				  const union power_supply_propval *val)
{
	struct rk818_power *pwr = power_supply_get_drvdata(psy);
	int limit;

	guard(mutex)(&pwr->lock);

	if (!pwr->ready)
		return -ENODATA;

	switch (psp) {
	case POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR:
		switch (val->intval) {
		case POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO:
			return regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1,
						  CHRG_EN, CHRG_EN);
		case POWER_SUPPLY_CHARGE_BEHAVIOUR_INHIBIT_CHARGE:
			return regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1,
						  CHRG_EN, 0);
		default:
			return -EINVAL;
		}
	case POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT:
		limit = max(pwr->info->constant_charge_current_max_ua,
			    rk818_chg_scale(pwr, rk818_chg_cur_ua[0]));
		if (val->intval <= 0 || val->intval > limit)
			return -EINVAL;
		return rk818_set_charge_current(pwr, val->intval);
	case POWER_SUPPLY_PROP_CONSTANT_CHARGE_VOLTAGE:
		limit = pwr->info->constant_charge_voltage_max_uv;
		if (val->intval < 4050000 || (limit > 0 && val->intval > limit))
			return -EINVAL;
		pwr->gauge.cfg.v_full_uv = val->intval - FULL_MARGIN_UV;
		return rk818_set_charge_voltage(pwr, val->intval);
	default:
		return -EINVAL;
	}
}

static int rk818_bat_property_is_writeable(struct power_supply *psy,
					   enum power_supply_property psp)
{
	return psp == POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR ||
	       psp == POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT ||
	       psp == POWER_SUPPLY_PROP_CONSTANT_CHARGE_VOLTAGE;
}

static const enum power_supply_property rk818_bat_props[] = {
	POWER_SUPPLY_PROP_STATUS,
	POWER_SUPPLY_PROP_HEALTH,
	POWER_SUPPLY_PROP_PRESENT,
	POWER_SUPPLY_PROP_TECHNOLOGY,
	POWER_SUPPLY_PROP_CAPACITY,
	POWER_SUPPLY_PROP_CAPACITY_LEVEL,
	POWER_SUPPLY_PROP_VOLTAGE_NOW,
	POWER_SUPPLY_PROP_VOLTAGE_OCV,
	POWER_SUPPLY_PROP_CURRENT_NOW,
	POWER_SUPPLY_PROP_CHARGE_NOW,
	POWER_SUPPLY_PROP_CHARGE_FULL,
	POWER_SUPPLY_PROP_CHARGE_FULL_DESIGN,
	POWER_SUPPLY_PROP_ENERGY_FULL_DESIGN,
	POWER_SUPPLY_PROP_VOLTAGE_MIN_DESIGN,
	POWER_SUPPLY_PROP_VOLTAGE_MAX_DESIGN,
	POWER_SUPPLY_PROP_CHARGE_TYPE,
	POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR,
	POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT,
	POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT_MAX,
	POWER_SUPPLY_PROP_CONSTANT_CHARGE_VOLTAGE,
	POWER_SUPPLY_PROP_CONSTANT_CHARGE_VOLTAGE_MAX,
	POWER_SUPPLY_PROP_CHARGE_TERM_CURRENT,
};

/* Same supply names as the drivers this replaces, so user space is unaffected. */
static const struct power_supply_desc rk818_bat_desc = {
	.name = "rk818-battery",
	.type = POWER_SUPPLY_TYPE_BATTERY,
	.properties = rk818_bat_props,
	.num_properties = ARRAY_SIZE(rk818_bat_props),
	.get_property = rk818_bat_get_property,
	.set_property = rk818_bat_set_property,
	.property_is_writeable = rk818_bat_property_is_writeable,
	.charge_behaviours = BIT(POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO) |
			     BIT(POWER_SUPPLY_CHARGE_BEHAVIOUR_INHIBIT_CHARGE),
};

static int rk818_usb_get_property(struct power_supply *psy,
				  enum power_supply_property psp,
				  union power_supply_propval *val)
{
	struct rk818_power *pwr = power_supply_get_drvdata(psy);
	int sts;

	guard(mutex)(&pwr->lock);

	switch (psp) {
	case POWER_SUPPLY_PROP_PRESENT:
	case POWER_SUPPLY_PROP_ONLINE:
	case POWER_SUPPLY_PROP_HEALTH:
		sts = rk818_read8(pwr, RK818_SUP_STS_REG);
		if (sts < 0)
			return sts;
		if (psp == POWER_SUPPLY_PROP_PRESENT)
			val->intval = !!(sts & SUP_USB_EXS);
		else if (psp == POWER_SUPPLY_PROP_ONLINE)
			val->intval = (sts & SUP_USB_EXS) && (sts & SUP_USB_EFF);
		else if (!(sts & SUP_USB_EXS))
			val->intval = POWER_SUPPLY_HEALTH_UNKNOWN;
		else if (((sts & SUP_CHG_STS_MASK) >> SUP_CHG_STS_SHIFT) == CHG_STS_USB_OV)
			val->intval = POWER_SUPPLY_HEALTH_OVERVOLTAGE;
		else if (sts & SUP_USB_EFF)
			val->intval = POWER_SUPPLY_HEALTH_GOOD;
		else
			val->intval = POWER_SUPPLY_HEALTH_UNSPEC_FAILURE;
		return 0;
	case POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT:
		return rk818_get_input_current(pwr, &val->intval);
	case POWER_SUPPLY_PROP_INPUT_VOLTAGE_LIMIT:
		return rk818_get_input_voltage(pwr, &val->intval);
	default:
		return -EINVAL;
	}
}

static int rk818_usb_set_property(struct power_supply *psy,
				  enum power_supply_property psp,
				  const union power_supply_propval *val)
{
	struct rk818_power *pwr = power_supply_get_drvdata(psy);

	guard(mutex)(&pwr->lock);

	switch (psp) {
	case POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT:
		return rk818_set_input_current(pwr, val->intval);
	case POWER_SUPPLY_PROP_INPUT_VOLTAGE_LIMIT:
		return rk818_set_input_voltage(pwr, val->intval);
	default:
		return -EINVAL;
	}
}

static int rk818_usb_property_is_writeable(struct power_supply *psy,
					   enum power_supply_property psp)
{
	return psp == POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT ||
	       psp == POWER_SUPPLY_PROP_INPUT_VOLTAGE_LIMIT;
}

/* Follow the current the Type-C port controller negotiated. */
static void rk818_usb_external_power_changed(struct power_supply *psy)
{
	struct rk818_power *pwr = power_supply_get_drvdata(psy);
	union power_supply_propval val;

	if (power_supply_get_property_from_supplier(psy, POWER_SUPPLY_PROP_CURRENT_MAX,
						    &val))
		return;

	scoped_guard(mutex, &pwr->lock) {
		/*
		 * Keep the boot loader's limit until the port reports a real
		 * one: dropping it early can starve the phone during boot.
		 */
		if (!pwr->apply_ilim) {
			if (!val.intval)
				return;
			pwr->apply_ilim = true;
		}
		rk818_set_input_current(pwr, max(val.intval, 500000));
		if (!pwr->ready)
			return;
	}

	mod_delayed_work(system_freezable_wq, &pwr->work, msecs_to_jiffies(500));
}

static const enum power_supply_property rk818_usb_props[] = {
	POWER_SUPPLY_PROP_PRESENT,
	POWER_SUPPLY_PROP_ONLINE,
	POWER_SUPPLY_PROP_HEALTH,
	POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT,
	POWER_SUPPLY_PROP_INPUT_VOLTAGE_LIMIT,
};

static const struct power_supply_desc rk818_usb_desc = {
	.name = "rk818-usb",
	.type = POWER_SUPPLY_TYPE_USB,
	.properties = rk818_usb_props,
	.num_properties = ARRAY_SIZE(rk818_usb_props),
	.get_property = rk818_usb_get_property,
	.set_property = rk818_usb_set_property,
	.property_is_writeable = rk818_usb_property_is_writeable,
	.external_power_changed = rk818_usb_external_power_changed,
};

/* --------------------------------------------------------------- interrupts */

static irqreturn_t rk818_event_irq(int irq, void *data)
{
	struct rk818_power *pwr = data;

	pm_wakeup_event(pwr->dev, 2000);
	if (pwr->ready)
		power_supply_changed(pwr->usb_psy);
	mod_delayed_work(system_freezable_wq, &pwr->work, msecs_to_jiffies(200));
	return IRQ_HANDLED;
}

/*
 * The low-battery interrupt stays asserted while the battery is low, so it is
 * kept off until the voltage recovers or a charger is attached.
 */
static irqreturn_t rk818_vb_low_irq(int irq, void *data)
{
	struct rk818_power *pwr = data;

	scoped_guard(mutex, &pwr->lock) {
		if (!pwr->vb_low_masked) {
			pwr->vb_low_masked = true;
			disable_irq_nosync(irq);
		}
	}

	dev_warn(pwr->dev, "battery voltage low\n");
	pm_wakeup_event(pwr->dev, 5000);
	mod_delayed_work(system_freezable_wq, &pwr->work, 0);
	return IRQ_HANDLED;
}

static int rk818_request_irqs(struct rk818_power *pwr)
{
	static const struct {
		int id;
		const char *name;
	} events[] = {
		{ RK818_IRQ_PLUG_IN, "rk818-plug-in" },
		{ RK818_IRQ_PLUG_OUT, "rk818-plug-out" },
		{ RK818_IRQ_CHG_OK, "rk818-charge-done" },
		{ RK818_IRQ_CHG_TE, "rk818-charge-timeout" },
		{ RK818_IRQ_CHG_TS1, "rk818-battery-temp" },
		{ RK818_IRQ_USB_OV, "rk818-usb-overvoltage" },
	};
	int irq, ret, i;

	for (i = 0; i < ARRAY_SIZE(events); i++) {
		irq = regmap_irq_get_virq(pwr->rk808->irq_data, events[i].id);
		if (irq < 0)
			return irq;
		ret = devm_request_threaded_irq(pwr->dev, irq, NULL, rk818_event_irq,
						IRQF_ONESHOT, events[i].name, pwr);
		if (ret)
			return ret;
		if (events[i].id == RK818_IRQ_PLUG_IN ||
		    events[i].id == RK818_IRQ_PLUG_OUT)
			enable_irq_wake(irq);
	}

	irq = regmap_irq_get_virq(pwr->rk808->irq_data, RK818_IRQ_VB_LO);
	if (irq < 0)
		return irq;
	pwr->vb_low_irq = irq;
	ret = devm_request_threaded_irq(pwr->dev, irq, NULL, rk818_vb_low_irq,
					IRQF_ONESHOT, "rk818-battery-low", pwr);
	if (ret)
		return ret;
	enable_irq_wake(irq);
	return 0;
}

/* ------------------------------------------------------------------ debugfs */

static int rk818_state_show(struct seq_file *m, void *unused)
{
	static const unsigned int regs[] = {
		RK818_VB_MON_REG, RK818_SUP_STS_REG, RK818_USB_CTRL_REG,
		RK818_CHRG_CTRL_REG1, RK818_CHRG_CTRL_REG2, RK818_CHRG_CTRL_REG3,
		RK818_BAT_CTRL_REG, RK818_TS_CTRL_REG, RK818_ADC_CTRL_REG,
		RK818_GGCON_REG, RK818_GGSTS_REG,
	};
	static const char * const chg[] = {
		"off", "dead-battery", "trickle", "cc/cv", "finished",
		"usb-overvoltage", "battery-temperature", "timer-expired",
	};
	struct rk818_power *pwr = m->private;
	const struct rk818_gauge *g = &pwr->gauge;
	s64 counter = 0;
	int i;

	guard(mutex)(&pwr->lock);

	rk818_read_vi(pwr);
	rk818_read_counter(pwr, &counter);

	seq_printf(m, "voltage_uv            %d\n", pwr->vbat_uv);
	seq_printf(m, "current_ua            %d\n", pwr->ibat_ua);
	seq_printf(m, "counter_uah           %lld\n", counter);
	seq_printf(m, "charger_state         %s\n",
		   chg[(pwr->sup_sts & SUP_CHG_STS_MASK) >> SUP_CHG_STS_SHIFT]);
	seq_printf(m, "usb_present/effective %d/%d\n",
		   !!(pwr->sup_sts & SUP_USB_EXS), !!(pwr->sup_sts & SUP_USB_EFF));
	seq_printf(m, "soc_pct               %d\n", pwr->res.soc_pct);
	seq_printf(m, "ocv_estimate_uv       %d\n", pwr->res.ocv_uv);
	seq_printf(m, "charge_full_uah       %d\n", g->fcc_uah);
	seq_printf(m, "learning              %d (from %d permille, %u s ago)\n",
		   g->learn_valid, g->learn_soc0_pm, g->learn_age_s);
	seq_printf(m, "drain/empty counters  %u/%u\n", g->drain_cnt, g->empty_cnt);
	seq_printf(m, "sense_resistor_uohm   %u (charger currents %sscaled)\n",
		   pwr->rsense_uohm, pwr->chg_scaled ? "" : "not ");
	seq_printf(m, "vcalib0/span          %u/%u\n", pwr->vcalib0, pwr->vcalib_span);
	seq_printf(m, "ioffset               %d\n", rk818_read16(pwr, RK818_IOFFSET_REGH));
	seq_printf(m, "poffset               %d\n",
		   (s8)rk818_read8(pwr, RK818_POFFSET_REG));
	seq_printf(m, "cal_offset            %d\n", rk818_read16(pwr, RK818_CAL_OFFSET_REGH));
	seq_printf(m, "current_code          %d\n",
		   rk818_code_to_ua(pwr, rk818_read16(pwr, RK818_BAT_CUR_AVG_REGH)) /
		   rk818_cur_lsb_ua(pwr));
	seq_printf(m, "relax_vol1/2_code     %d/%d\n",
		   rk818_read16(pwr, RK818_RELAX_VOL1_REGH),
		   rk818_read16(pwr, RK818_RELAX_VOL2_REGH));
	seq_printf(m, "poweron_ocv_code      %d\n", rk818_read16(pwr, RK818_BAT_OCV_REGH));
	seq_printf(m, "ts1_adc_code          %d\n", rk818_read16(pwr, RK818_TS1_ADC_REGH));
	for (i = 0; i < ARRAY_SIZE(regs); i++)
		seq_printf(m, "reg %#04x              %#04x\n", regs[i],
			   rk818_read8(pwr, regs[i]));
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(rk818_state);

/*
 * Zero the current measurement. With charging switched off and USB power
 * running the phone, no current flows through the battery, so whatever the
 * ADC reads is offset. Run it on an idle phone with a good charger attached:
 *
 *   echo 1 > /sys/kernel/debug/rk818-power/calibrate_zero
 */
static int rk818_calibrate_zero(struct rk818_power *pwr)
{
	int ioffset, coffset, code, ctrl, ret, i;

	guard(mutex)(&pwr->lock);

	ret = rk818_read8(pwr, RK818_SUP_STS_REG);
	if (ret < 0)
		return ret;
	if (!(ret & SUP_USB_EXS) || !(ret & SUP_USB_EFF))
		return -ENODEV;

	ioffset = rk818_read16(pwr, RK818_IOFFSET_REGH);
	coffset = rk818_read16(pwr, RK818_CAL_OFFSET_REGH);
	ctrl = rk818_read8(pwr, RK818_CHRG_CTRL_REG1);
	if (ioffset < 0 || coffset < 0 || ctrl < 0)
		return -EIO;

	regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_EN, 0);

	ret = -ERANGE;
	for (i = 0; i < 6; i++) {
		msleep(2500);
		code = rk818_read16(pwr, RK818_BAT_CUR_AVG_REGH);
		if (code < 0) {
			ret = code;
			break;
		}
		code = rk818_code_to_ua(pwr, code) / rk818_cur_lsb_ua(pwr);
		if (abs(code) <= 1) {
			ret = regmap_write(pwr->regmap, RK818_POFFSET_REG,
					   (u8)(coffset - ioffset));
			break;
		}
		coffset += code;
		if (abs(coffset - ioffset) > POFFSET_MAX)
			break;
		rk818_write16(pwr, RK818_CAL_OFFSET_REGH, coffset);
	}

	if (ret) {
		/* Put back the offset that was in use before the attempt. */
		int poffset;

		if (!rk818_read_poffset(pwr, &poffset))
			rk818_write16(pwr, RK818_CAL_OFFSET_REGH, ioffset + poffset);
	}

	regmap_update_bits(pwr->regmap, RK818_CHRG_CTRL_REG1, CHRG_EN, ctrl & CHRG_EN);
	return ret;
}

static int rk818_calibrate_set(void *data, u64 val)
{
	return val == 1 ? rk818_calibrate_zero(data) : -EINVAL;
}
DEFINE_DEBUGFS_ATTRIBUTE(rk818_calibrate_fops, NULL, rk818_calibrate_set, "%llu\n");

/* -------------------------------------------------------------------- probe */

static u32 rk818_sense_resistor(struct device *dev)
{
	struct device_node *legacy;
	u32 val;

	if (!device_property_read_u32(dev, "rockchip,sense-resistor-micro-ohms", &val) &&
	    val)
		return val;

	/* Device trees written for the vendor driver give milliohms in a sibling. */
	legacy = of_get_child_by_name(dev->parent->of_node, "battery");
	if (legacy) {
		int ret = of_property_read_u32(legacy, "sample_res", &val);

		of_node_put(legacy);
		if (!ret && val)
			return val * 1000;
	}

	dev_warn(dev, "no sense resistor given, assuming 20 mOhm\n");
	return RSENSE_REF_UOHM;
}

static void rk818_power_cleanup(void *data)
{
	struct rk818_power *pwr = data;

	cancel_delayed_work_sync(&pwr->work);
	debugfs_remove_recursive(pwr->debugfs);
}

static int rk818_power_probe(struct platform_device *pdev)
{
	struct rk808 *rk808 = dev_get_drvdata(pdev->dev.parent);
	struct power_supply_config cfg = { };
	struct device *dev = &pdev->dev;
	struct rk818_power *pwr;
	int ret;

	pwr = devm_kzalloc(dev, sizeof(*pwr), GFP_KERNEL);
	if (!pwr)
		return -ENOMEM;

	pwr->dev = dev;
	pwr->rk808 = rk808;
	pwr->regmap = rk808->regmap;
	pwr->rsense_uohm = rk818_sense_resistor(dev);
	pwr->chg_scaled = device_property_read_bool(dev, "rockchip,charge-current-scaled");
	ret = devm_mutex_init(dev, &pwr->lock);
	if (ret)
		return ret;
	INIT_DEFERRABLE_WORK(&pwr->work, rk818_power_work);
	platform_set_drvdata(pdev, pwr);

	cfg.drv_data = pwr;
	cfg.fwnode = dev_fwnode(dev);

	pwr->usb_psy = devm_power_supply_register(dev, &rk818_usb_desc, &cfg);
	if (IS_ERR(pwr->usb_psy))
		return dev_err_probe(dev, PTR_ERR(pwr->usb_psy),
				     "cannot register the USB supply\n");

	pwr->bat_psy = devm_power_supply_register(dev, &rk818_bat_desc, &cfg);
	if (IS_ERR(pwr->bat_psy))
		return dev_err_probe(dev, PTR_ERR(pwr->bat_psy),
				     "cannot register the battery supply\n");

	ret = power_supply_get_battery_info(pwr->bat_psy, &pwr->info);
	if (ret)
		return dev_err_probe(dev, ret, "no monitored-battery description\n");

	if (pwr->info->charge_full_design_uah <= 0 ||
	    pwr->info->voltage_min_design_uv <= 0)
		return dev_err_probe(dev, -EINVAL,
				     "battery needs charge-full-design and voltage-min-design\n");

	scoped_guard(mutex, &pwr->lock) {
		ret = rk818_gauge_hw_init(pwr);
		if (ret)
			return dev_err_probe(dev, ret, "fuel gauge setup failed\n");

		ret = rk818_charger_init(pwr);
		if (ret)
			return dev_err_probe(dev, ret, "charger setup failed\n");

		ret = rk818_gauge_start(pwr);
		if (ret)
			return ret;

		ret = rk818_power_update(pwr);
		if (ret)
			return dev_err_probe(dev, ret, "first sample failed\n");
		pwr->ready = true;
	}

	ret = devm_add_action_or_reset(dev, rk818_power_cleanup, pwr);
	if (ret)
		return ret;

	device_init_wakeup(dev, true);
	ret = rk818_request_irqs(pwr);
	if (ret)
		return dev_err_probe(dev, ret, "cannot request interrupts\n");

	pwr->debugfs = debugfs_create_dir("rk818-power", NULL);
	debugfs_create_file("state", 0400, pwr->debugfs, pwr, &rk818_state_fops);
	debugfs_create_file("calibrate_zero", 0200, pwr->debugfs, pwr,
			    &rk818_calibrate_fops);

	rk818_usb_external_power_changed(pwr->usb_psy);
	power_supply_changed(pwr->bat_psy);
	mod_delayed_work(system_freezable_wq, &pwr->work, msecs_to_jiffies(POLL_USB_MS));

	dev_info(dev, "%d %%, %d mV, capacity %d mAh, sense resistor %u uOhm\n",
		 pwr->res.soc_pct, pwr->vbat_uv / 1000, pwr->gauge.fcc_uah / 1000,
		 pwr->rsense_uohm);
	return 0;
}

static void rk818_power_shutdown(struct platform_device *pdev)
{
	struct rk818_power *pwr = platform_get_drvdata(pdev);

	cancel_delayed_work_sync(&pwr->work);
	guard(mutex)(&pwr->lock);
	rk818_power_update(pwr);
}

static int rk818_power_suspend(struct device *dev)
{
	struct rk818_power *pwr = dev_get_drvdata(dev);

	cancel_delayed_work_sync(&pwr->work);
	guard(mutex)(&pwr->lock);
	rk818_power_update(pwr);	/* a failed sample must not block suspend */
	return 0;
}

static int rk818_power_resume(struct device *dev)
{
	struct rk818_power *pwr = dev_get_drvdata(dev);

	/* The next sample picks up the time slept and any rested voltage. */
	mod_delayed_work(system_freezable_wq, &pwr->work, 0);
	return 0;
}

static DEFINE_SIMPLE_DEV_PM_OPS(rk818_power_pm, rk818_power_suspend, rk818_power_resume);

static const struct of_device_id rk818_power_of_match[] = {
	{ .compatible = "rockchip,rk818-charger" },
	{ }
};
MODULE_DEVICE_TABLE(of, rk818_power_of_match);

static struct platform_driver rk818_power_driver = {
	.probe = rk818_power_probe,
	.shutdown = rk818_power_shutdown,
	.driver = {
		.name = "rk818-charger",
		.of_match_table = rk818_power_of_match,
		.pm = pm_sleep_ptr(&rk818_power_pm),
	},
};
module_platform_driver(rk818_power_driver);

MODULE_DESCRIPTION("RK818 charger and fuel gauge");
MODULE_LICENSE("GPL");
MODULE_ALIAS("platform:rk818-charger");
