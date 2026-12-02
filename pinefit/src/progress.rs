//! Slow-burn progression system: Points (XP), Stars, Ranks, Streaks, and Long-Term Achievements.

use crate::config::{Intensity, PineFitConfig, SessionMode};

#[derive(Debug, Clone)]
pub struct RankInfo {
    pub level: u32,
    pub title: &'static str,
    pub current_pts: u64,
    pub next_level_pts: u64,
    pub fraction: f64,
}

const RANK_THRESHOLDS: &[(u64, &str)] = &[
    (0, "Fresh Sprout"),
    (120, "Morning Mover"),
    (320, "Steady Walker"),
    (650, "Rhythm Runner"),
    (1_100, "Core Challenger"),
    (1_750, "Endurance Ace"),
    (2_600, "Iron Consistency"),
    (3_700, "Anime Vanguard"),
    (5_000, "Summit Striker"),
    (6_500, "PineFit Legend"),
];

pub fn rank_for_points(points: u64) -> RankInfo {
    for idx in (0..RANK_THRESHOLDS.len()).rev() {
        let (start, title) = RANK_THRESHOLDS[idx];
        if points >= start {
            if idx + 1 < RANK_THRESHOLDS.len() {
                let next = RANK_THRESHOLDS[idx + 1].0;
                let span = (next - start).max(1) as f64;
                return RankInfo {
                    level: (idx + 1) as u32,
                    title,
                    current_pts: points,
                    next_level_pts: next,
                    fraction: ((points - start) as f64 / span).clamp(0.0, 1.0),
                };
            } else {
                // Beyond Lv 10, every +2500 pts advances an aura tier slowly over months
                let extra = points - start;
                let extra_lv = (extra / 2500) as u32;
                let band_start = start + u64::from(extra_lv) * 2500;
                let next = band_start + 2500;
                return RankInfo {
                    level: 10 + extra_lv,
                    title,
                    current_pts: points,
                    next_level_pts: next,
                    fraction: ((points - band_start) as f64 / 2500.0).clamp(0.0, 1.0),
                };
            }
        }
    }
    RankInfo {
        level: 1,
        title: "Fresh Sprout",
        current_pts: points,
        next_level_pts: 120,
        fraction: 0.0,
    }
}

pub struct AchievementDef {
    pub id: &'static str,
    pub title: &'static str,
    pub description: &'static str,
    pub reward_stars: u32,
    pub target: u32,
    pub metric: fn(&PineFitConfig) -> u32,
}

#[derive(Debug, Clone)]
pub struct AchievementStatus {
    pub title: &'static str,
    pub description: &'static str,
    pub reward_stars: u32,
    pub current: u32,
    pub target: u32,
    pub unlocked: bool,
}

fn m_sessions(c: &PineFitConfig) -> u32 {
    c.total_sessions_done
}
fn m_best_streak(c: &PineFitConfig) -> u32 {
    c.best_streak_days
}
fn m_outdoor(c: &PineFitConfig) -> u32 {
    c.outdoor_sessions_done
}
fn m_mat(c: &PineFitConfig) -> u32 {
    c.mat_sessions_done
}
fn m_equip(c: &PineFitConfig) -> u32 {
    c.equipment_sessions_done
}
fn m_minutes(c: &PineFitConfig) -> u32 {
    c.total_minutes
}

const ACHIEVEMENTS: &[AchievementDef] = &[
    AchievementDef {
        id: "first_step",
        title: "First Step",
        description: "Complete your first PineFit session",
        reward_stars: 1,
        target: 1,
        metric: m_sessions,
    },
    AchievementDef {
        id: "week_habit",
        title: "Weekly Rhythm",
        description: "Complete 5 sessions",
        reward_stars: 1,
        target: 5,
        metric: m_sessions,
    },
    AchievementDef {
        id: "steady_15",
        title: "Momentum Builder",
        description: "Complete 15 sessions",
        reward_stars: 2,
        target: 15,
        metric: m_sessions,
    },
    AchievementDef {
        id: "dedicated_50",
        title: "Dedicated Athlete",
        description: "Complete 50 sessions over time",
        reward_stars: 3,
        target: 50,
        metric: m_sessions,
    },
    AchievementDef {
        id: "century_club",
        title: "Century Finisher",
        description: "Reach 100 completed workouts",
        reward_stars: 5,
        target: 100,
        metric: m_sessions,
    },
    AchievementDef {
        id: "streak_3",
        title: "Three-Day Spark",
        description: "Train 3 consecutive calendar days",
        reward_stars: 1,
        target: 3,
        metric: m_best_streak,
    },
    AchievementDef {
        id: "streak_7",
        title: "Unbroken Week",
        description: "Hold a 7-day active streak",
        reward_stars: 2,
        target: 7,
        metric: m_best_streak,
    },
    AchievementDef {
        id: "streak_30",
        title: "Month of Steel",
        description: "Hold a 30-day active streak",
        reward_stars: 5,
        target: 30,
        metric: m_best_streak,
    },
    AchievementDef {
        id: "outdoor_explorer",
        title: "Fresh Air Strider",
        description: "Finish 3 Outdoor Walk / Run sessions",
        reward_stars: 1,
        target: 3,
        metric: m_outdoor,
    },
    AchievementDef {
        id: "mat_master",
        title: "Mat & Core Zen",
        description: "Finish 5 Indoor Mat sessions",
        reward_stars: 1,
        target: 5,
        metric: m_mat,
    },
    AchievementDef {
        id: "gear_up",
        title: "Resistance Crafter",
        description: "Finish 3 sessions with Weights or Elastic",
        reward_stars: 1,
        target: 3,
        metric: m_equip,
    },
    AchievementDef {
        id: "minutes_300",
        title: "Five-Hour Club",
        description: "Accumulate 300 total training minutes",
        reward_stars: 2,
        target: 300,
        metric: m_minutes,
    },
];

#[derive(Debug, Clone)]
pub struct CompletionReward {
    pub points_earned: u64,
    pub stars_earned: u32,
    pub newly_unlocked: Vec<&'static str>,
    pub ranked_up: Option<(u32, &'static str)>,
}

/// Apply gradual XP, star milestones, streak update, and achievements after completing a session.
pub fn record_completed_workout(
    cfg: &mut PineFitConfig,
    duration_mins_completed: u32,
    local_day: u32,
    weekday_idx: usize,
) -> CompletionReward {
    let prev_rank = rank_for_points(cfg.points).level;
    let prev_pts = cfg.points;

    if weekday_idx < 7 {
        cfg.week_completions[weekday_idx] = cfg.week_completions[weekday_idx].saturating_add(1);
    }
    cfg.total_sessions_done = cfg.total_sessions_done.saturating_add(1);
    let mins = duration_mins_completed.max(1);
    cfg.total_minutes = cfg.total_minutes.saturating_add(mins);

    match cfg.session_mode {
        SessionMode::OutdoorWalkRun => {
            cfg.outdoor_sessions_done = cfg.outdoor_sessions_done.saturating_add(1);
        }
        SessionMode::IndoorMat | SessionMode::IndoorAll => {
            cfg.mat_sessions_done = cfg.mat_sessions_done.saturating_add(1);
        }
        SessionMode::IndoorStanding => {}
    }
    if (cfg.has_weights || cfg.has_elastic) && cfg.session_mode != SessionMode::OutdoorWalkRun {
        cfg.equipment_sessions_done = cfg.equipment_sessions_done.saturating_add(1);
    }

    // Calendar streak tracking
    if cfg.last_workout_day_num == 0 {
        cfg.current_streak_days = 1;
    } else if local_day == cfg.last_workout_day_num {
        if cfg.current_streak_days == 0 {
            cfg.current_streak_days = 1;
        }
    } else if local_day == cfg.last_workout_day_num.saturating_add(1) {
        cfg.current_streak_days = cfg.current_streak_days.saturating_add(1);
    } else {
        cfg.current_streak_days = 1;
    }
    cfg.last_workout_day_num = local_day;
    cfg.best_streak_days = cfg.best_streak_days.max(cfg.current_streak_days);

    // Slow-burn point curve: steady rewards per minute + modest consistency bonus
    let mult: u64 = match cfg.intensity {
        Intensity::Gentle => 2,
        Intensity::Moderate => 3,
        Intensity::Intense => 4,
    };
    let streak_bonus = u64::from((cfg.current_streak_days.min(10) / 2) * 2);
    let points_earned = (u64::from(mins) * mult) + streak_bonus;
    cfg.points = cfg.points.saturating_add(points_earned);

    // 1 Star earned slowly for each 100 cumulative points milestone crossed
    let milestone_stars = ((cfg.points / 100).saturating_sub(prev_pts / 100)) as u32;
    let mut stars_earned = milestone_stars;
    let mut newly_unlocked = Vec::new();

    for def in ACHIEVEMENTS {
        if !cfg.unlocked_achievements.iter().any(|id| id == def.id)
            && (def.metric)(cfg) >= def.target
        {
            cfg.unlocked_achievements.push(def.id.to_string());
            stars_earned = stars_earned.saturating_add(def.reward_stars);
            newly_unlocked.push(def.title);
        }
    }
    cfg.stars = cfg.stars.saturating_add(stars_earned);

    let new_rank = rank_for_points(cfg.points);
    let ranked_up = (new_rank.level > prev_rank).then_some((new_rank.level, new_rank.title));

    CompletionReward {
        points_earned,
        stars_earned,
        newly_unlocked,
        ranked_up,
    }
}

pub fn achievement_statuses(cfg: &PineFitConfig) -> Vec<AchievementStatus> {
    ACHIEVEMENTS
        .iter()
        .map(|def| {
            let unlocked = cfg.unlocked_achievements.iter().any(|id| id == def.id);
            let cur = (def.metric)(cfg).min(def.target);
            AchievementStatus {
                title: def.title,
                description: def.description,
                reward_stars: def.reward_stars,
                current: if unlocked { def.target } else { cur },
                target: def.target,
                unlocked,
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slow_progression_streaks_ranks_and_achievements() {
        let mut cfg = PineFitConfig::default();
        cfg.intensity = Intensity::Moderate; // 3 pts/min

        // Day 100: 15 min => 45 pts + First Step (+1 star), rank still Lv 1 (<120 pts)
        let r1 = record_completed_workout(&mut cfg, 15, 100, 0);
        assert_eq!(r1.points_earned, 45);
        assert_eq!(r1.stars_earned, 1);
        assert!(r1.newly_unlocked.contains(&"First Step"));
        assert!(r1.ranked_up.is_none());
        assert_eq!(cfg.current_streak_days, 1);

        // Day 101: 20 min + streak 2 bonus (+2) = 62 pts -> total 107 (crosses 100 milestone -> +1 star)
        let r2 = record_completed_workout(&mut cfg, 20, 101, 1);
        assert_eq!(r2.points_earned, 62);
        assert_eq!(r2.stars_earned, 1);
        assert_eq!(cfg.current_streak_days, 2);

        // Day 102: 15 min + streak 3 bonus (+2) = 47 pts -> total 154 (ranks up to Lv 2, unlocks 3-Day Spark +1 star)
        let r3 = record_completed_workout(&mut cfg, 15, 102, 2);
        assert_eq!(r3.ranked_up, Some((2, "Morning Mover")));
        assert!(r3.newly_unlocked.contains(&"Three-Day Spark"));
        assert_eq!(cfg.current_streak_days, 3);
        assert_eq!(cfg.best_streak_days, 3);

        // Gap until Day 106 resets current_streak to 1, preserves best_streak_days = 3
        let _r4 = record_completed_workout(&mut cfg, 10, 106, 6);
        assert_eq!(cfg.current_streak_days, 1);
        assert_eq!(cfg.best_streak_days, 3);
        // No duplicate First Step unlock
        assert_eq!(
            cfg.unlocked_achievements
                .iter()
                .filter(|id| *id == "first_step")
                .count(),
            1
        );
    }
}
