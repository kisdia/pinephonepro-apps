/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * State-of-charge estimator for the RK818 fuel gauge.
 *
 * This file and rk818_gauge.c contain no register access and no kernel
 * services, so the same code is built into the driver and into the
 * user-space test suite (kernel/rk818-power/tests).
 *
 * Units: microvolts, microamps, microamp-hours, seconds. Battery current
 * is positive while charging. State of charge is kept in per-mille.
 */
#ifndef RK818_GAUGE_H
#define RK818_GAUGE_H

#ifdef __KERNEL__
#include <linux/types.h>
#else
#include <stdbool.h>
#include <stdint.h>
typedef int32_t s32;
typedef int64_t s64;
typedef uint32_t u32;
typedef uint8_t u8;
#endif

/* Open-circuit voltage curve, sorted from the highest voltage down. */
struct rk818_gauge_ocv_point {
	s32 ocv_uv;
	s32 soc_pct;
};

struct rk818_gauge_config {
	const struct rk818_gauge_ocv_point *ocv;
	int ocv_len;
	s32 design_uah;		/* charge-full-design */
	s32 r_int_uohm;		/* battery internal resistance */
	s32 v_empty_uv;		/* voltage-min-design: empty under load */
	s32 v_full_uv;		/* minimum voltage for a "charge done" to count */
};

enum rk818_gauge_chg {
	RK818_GAUGE_CHG_NONE,		/* charger off or no input */
	RK818_GAUGE_CHG_PRECHARGE,	/* dead-battery or trickle charge */
	RK818_GAUGE_CHG_FAST,		/* constant current / constant voltage */
	RK818_GAUGE_CHG_DONE,		/* charger terminated */
	RK818_GAUGE_CHG_FAULT,		/* input over-voltage, temperature, timer */
};

enum rk818_gauge_status {
	RK818_GAUGE_STATUS_DISCHARGING,
	RK818_GAUGE_STATUS_CHARGING,
	RK818_GAUGE_STATUS_NOT_CHARGING,
	RK818_GAUGE_STATUS_FULL,
};

enum rk818_gauge_level {
	RK818_GAUGE_LEVEL_CRITICAL,
	RK818_GAUGE_LEVEL_LOW,
	RK818_GAUGE_LEVEL_NORMAL,
	RK818_GAUGE_LEVEL_FULL,
};

/* One reading of the hardware, taken by the driver. */
struct rk818_gauge_sample {
	s64 counter_uah;	/* coulomb counter */
	s32 vbat_uv;
	s32 ibat_ua;
	s32 relax_uv;		/* rested battery voltage, 0 if none is new */
	u32 dt_s;		/* time since the previous sample, incl. suspend */
	bool usb_present;
	enum rk818_gauge_chg chg;
};

/* What the driver should report and do after a sample. */
struct rk818_gauge_result {
	s32 soc_pct;		/* smoothed, for POWER_SUPPLY_PROP_CAPACITY */
	s64 charge_now_uah;
	s32 charge_full_uah;
	s32 ocv_uv;		/* resistance-compensated battery voltage */
	enum rk818_gauge_status status;
	enum rk818_gauge_level level;
	bool set_counter;	/* write charge_now_uah to the coulomb counter */
	bool fcc_changed;	/* persist charge_full_uah */
	bool want_recharge;	/* charger is done but the battery has drained */
};

struct rk818_gauge {
	struct rk818_gauge_config cfg;
	s32 fcc_uah;		/* learned full-charge capacity */
	s32 soc_pct;		/* smoothed percentage, -1 until first sample */
	enum rk818_gauge_chg prev_chg;
	u8 drain_cnt;		/* samples of battery drain while on USB */
	u8 idle_cnt;
	u8 empty_cnt;		/* samples at or below v_empty_uv */
	/* full-capacity learning: armed by a rest anchor at low charge */
	bool learn_valid;
	s64 learn_q0_uah;
	s32 learn_soc0_pm;
	u32 learn_age_s;
};

int rk818_gauge_init(struct rk818_gauge *g,
		     const struct rk818_gauge_config *cfg, s32 fcc_uah);
s32 rk818_gauge_ocv_to_permille(const struct rk818_gauge *g, s32 ocv_uv,
				s32 *slope_uv_per_pct);
s64 rk818_gauge_ocv_to_uah(const struct rk818_gauge *g, s32 ocv_uv);
void rk818_gauge_update(struct rk818_gauge *g,
			const struct rk818_gauge_sample *s,
			struct rk818_gauge_result *r);

#endif /* RK818_GAUGE_H */
