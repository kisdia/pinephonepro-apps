//! Exercise library and adaptive routine generator supporting indoor (standing/mat),
//! outdoor (walk/run), and optional weights/elastic resistance bands.

use crate::config::{Focus, Intensity, PineFitConfig, SessionMode};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AnimePose {
    JumpingJacks,
    Squat,
    JumpSquat,
    PushUp,
    Plank,
    SidePlank,
    Lunge,
    HighKnees,
    Burpee,
    MountainClimber,
    Crunch,
    GluteBridge,
    WallSit,
    Stretch,
    Rest,
    OutdoorWalk,
    OutdoorRun,
    DumbbellPress,
    DumbbellRow,
    BandPull,
    Superman,
    ShadowBox,
    CalfRaise,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnvironmentTag {
    Standing,
    Mat,
    Outdoor,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EquipReq {
    None,
    Weights,
    Elastic,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StepKind {
    Warmup,
    Work,
    Rest,
    Cooldown,
}

impl StepKind {
    pub fn label(self) -> &'static str {
        match self {
            Self::Warmup => "WARM UP",
            Self::Work => "ACTIVE",
            Self::Rest => "REST",
            Self::Cooldown => "COOL DOWN",
        }
    }
}

#[derive(Clone, Copy)]
struct ExerciseDef {
    name: &'static str,
    muscle: &'static str,
    cue: &'static str,
    pose: AnimePose,
    min_intensity: Intensity,
    focus_mask: u8,
    env: EnvironmentTag,
    equip: EquipReq,
}

const F_CARDIO: u8 = 1 << 0;
const F_UPPER_CORE: u8 = 1 << 1;
const F_LOWER: u8 = 1 << 2;
const F_ALL: u8 = F_CARDIO | F_UPPER_CORE | F_LOWER;

const EXERCISES: &[ExerciseDef] = &[
    // ==================== INDOOR STANDING (NO EQUIPMENT) ====================
    ExerciseDef {
        name: "Jumping Jacks",
        muscle: "Full Body Cardio",
        cue: "Soft knees, sweep arms overhead cleanly",
        pose: AnimePose::JumpingJacks,
        min_intensity: Intensity::Gentle,
        focus_mask: F_CARDIO | F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Bodyweight Squats",
        muscle: "Quads & Glutes",
        cue: "Chest tall, sit hips back cleanly",
        pose: AnimePose::Squat,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Wide Sumo Squats",
        muscle: "Inner Thighs & Glutes",
        cue: "Turn toes out 45 degrees and press knees wide",
        pose: AnimePose::Squat,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Alternating Reverse Lunges",
        muscle: "Glutes, Quads & Balance",
        cue: "Step back smoothly, front knee tracks toes",
        pose: AnimePose::Lunge,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Curtsy Lunges",
        muscle: "Glute Medius & Quads",
        cue: "Cross back leg softly behind while keeping hips square",
        pose: AnimePose::Lunge,
        min_intensity: Intensity::Moderate,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "High Knees March / Sprint",
        muscle: "Cardio & Hip Flexors",
        cue: "Drive knees up toward waist and pump arms",
        pose: AnimePose::HighKnees,
        min_intensity: Intensity::Gentle,
        focus_mask: F_CARDIO | F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Shadow Boxing Jab-Cross",
        muscle: "Shoulders, Core & Cardio",
        cue: "Pivot hips on punches, keep guard hands up",
        pose: AnimePose::ShadowBox,
        min_intensity: Intensity::Gentle,
        focus_mask: F_CARDIO | F_UPPER_CORE,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Standing Calf Raises",
        muscle: "Calves & Ankle Stability",
        cue: "Rise tall onto tiptoes and pause for 1 second",
        pose: AnimePose::CalfRaise,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Standing Oblique Knee-to-Elbow",
        muscle: "Obliques & Hip Flexors",
        cue: "Crunch side ribs toward raised knee without hunching",
        pose: AnimePose::HighKnees,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE | F_CARDIO,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Wall Sit Hold",
        muscle: "Quads Endurance",
        cue: "Press back into wall, steady slow breathing",
        pose: AnimePose::WallSit,
        min_intensity: Intensity::Moderate,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Skater Hops",
        muscle: "Agility, Glutes & Cardio",
        cue: "Bound side to side and stick the landing cleanly",
        pose: AnimePose::HighKnees,
        min_intensity: Intensity::Moderate,
        focus_mask: F_CARDIO | F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Wall Push-Ups",
        muscle: "Chest & Shoulders",
        cue: "Place palms on wall, brace core in a straight line",
        pose: AnimePose::PushUp,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Speed Punches & Duck",
        muscle: "Upper Body Cardio",
        cue: "Fast crisp punches paired with mini squat ducks",
        pose: AnimePose::ShadowBox,
        min_intensity: Intensity::Moderate,
        focus_mask: F_CARDIO | F_UPPER_CORE,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Jump Squats",
        muscle: "Explosive Legs & Cardio",
        cue: "Land softly with bent knees straight into next rep",
        pose: AnimePose::JumpSquat,
        min_intensity: Intensity::Intense,
        focus_mask: F_CARDIO | F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Split Squat Pulses",
        muscle: "Quads & Glutes",
        cue: "Stay upright in split stance with smooth rhythmic pulses",
        pose: AnimePose::Lunge,
        min_intensity: Intensity::Intense,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::None,
    },

    // ==================== INDOOR MAT / FLOOR (NO EQUIPMENT) ====================
    ExerciseDef {
        name: "Incline or Knee Push-Ups",
        muscle: "Chest, Shoulders & Arms",
        cue: "Keep torso long and lower chest with control",
        pose: AnimePose::PushUp,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Standard Push-Ups",
        muscle: "Chest, Triceps & Core",
        cue: "Elbows at 45 degrees, squeeze glutes and abs",
        pose: AnimePose::PushUp,
        min_intensity: Intensity::Moderate,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Diamond Push-Ups",
        muscle: "Triceps & Inner Chest",
        cue: "Form a triangle with hands and keep elbows close",
        pose: AnimePose::PushUp,
        min_intensity: Intensity::Intense,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Forearm Plank Hold",
        muscle: "Deep Core & Shoulders",
        cue: "Pull belly button in, keep hips level with shoulders",
        pose: AnimePose::Plank,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Plank Shoulder Taps",
        muscle: "Anti-Rotation Core",
        cue: "Keep hips rock steady as each hand taps opposite shoulder",
        pose: AnimePose::Plank,
        min_intensity: Intensity::Moderate,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Side Plank Hip Pulse",
        muscle: "Obliques & Hip Stabilizers",
        cue: "Lift bottom hip tall and stack shoulders cleanly",
        pose: AnimePose::SidePlank,
        min_intensity: Intensity::Moderate,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Mountain Climbers",
        muscle: "Core, Shoulders & Cardio",
        cue: "Hands under shoulders, drive knees swiftly forward",
        pose: AnimePose::MountainClimber,
        min_intensity: Intensity::Moderate,
        focus_mask: F_CARDIO | F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Bicycle Crunches",
        muscle: "Abs & Obliques",
        cue: "Rotate ribcage slowly, elbow toward opposite knee",
        pose: AnimePose::Crunch,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Flutter Kicks",
        muscle: "Lower Abs & Hip Flexors",
        cue: "Press lower back firmly into mat with small crisp kicks",
        pose: AnimePose::Crunch,
        min_intensity: Intensity::Moderate,
        focus_mask: F_UPPER_CORE | F_CARDIO,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Glute Bridges",
        muscle: "Glutes & Hamstrings",
        cue: "Drive through heels and pause cleanly at the top",
        pose: AnimePose::GluteBridge,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER | F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Single-Leg Glute Bridge",
        muscle: "Glutes & Hamstrings",
        cue: "Switch legs halfway while keeping hips square",
        pose: AnimePose::GluteBridge,
        min_intensity: Intensity::Moderate,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Superman Back Extensions",
        muscle: "Lower Back & Rear Shoulders",
        cue: "Lift chest and thighs gently with neck long",
        pose: AnimePose::Superman,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE | F_LOWER,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "No-Equipment Burpees",
        muscle: "Full Body Power",
        cue: "Drop to solid plank, pop feet forward, spring up",
        pose: AnimePose::Burpee,
        min_intensity: Intensity::Intense,
        focus_mask: F_CARDIO | F_ALL,
        env: EnvironmentTag::Mat,
        equip: EquipReq::None,
    },

    // ==================== OPTIONAL WEIGHTS / DUMBBELLS ====================
    ExerciseDef {
        name: "Dumbbell Goblet Squats",
        muscle: "Quads, Glutes & Core (Weights)",
        cue: "Hold weight at chest, elbows inside knees at depth",
        pose: AnimePose::Squat,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER | F_ALL,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Weights,
    },
    ExerciseDef {
        name: "Dumbbell Overhead Press",
        muscle: "Shoulders & Triceps (Weights)",
        cue: "Ribs tucked, press weights straight overhead smoothly",
        pose: AnimePose::DumbbellPress,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE | F_ALL,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Weights,
    },
    ExerciseDef {
        name: "Dumbbell Bent-Over Rows",
        muscle: "Upper Back & Biceps (Weights)",
        cue: "Hinge hips back with flat spine, squeeze shoulder blades",
        pose: AnimePose::DumbbellRow,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE | F_ALL,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Weights,
    },
    ExerciseDef {
        name: "Weighted Reverse Lunges",
        muscle: "Glutes & Quads (Weights)",
        cue: "Hold dumbbells by sides, keep torso proud",
        pose: AnimePose::Lunge,
        min_intensity: Intensity::Moderate,
        focus_mask: F_LOWER,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Weights,
    },
    ExerciseDef {
        name: "Dumbbell Thrusters",
        muscle: "Full Body Strength & Cardio (Weights)",
        cue: "Squat deep and use leg drive to press weights overhead",
        pose: AnimePose::DumbbellPress,
        min_intensity: Intensity::Intense,
        focus_mask: F_CARDIO | F_ALL,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Weights,
    },
    ExerciseDef {
        name: "Dumbbell Floor Chest Press",
        muscle: "Chest & Triceps (Weights, Mat)",
        cue: "Tap elbows gently on mat and press back up strongly",
        pose: AnimePose::GluteBridge,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::Weights,
    },
    ExerciseDef {
        name: "Weighted Russian Twists",
        muscle: "Obliques & Core (Weights, Mat)",
        cue: "Rotate weight side to side with long lifted spine",
        pose: AnimePose::Crunch,
        min_intensity: Intensity::Moderate,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::Weights,
    },

    // ==================== OPTIONAL ELASTIC / RESISTANCE BAND ====================
    ExerciseDef {
        name: "Elastic Band Pull-Aparts",
        muscle: "Rear Shoulders & Posture (Elastic)",
        cue: "Stretch elastic band across chest, control the return",
        pose: AnimePose::BandPull,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE | F_ALL,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Elastic,
    },
    ExerciseDef {
        name: "Banded Resistance Squats",
        muscle: "Glutes & Quads (Elastic)",
        cue: "Push knees outward against band tension through every rep",
        pose: AnimePose::Squat,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER | F_ALL,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Elastic,
    },
    ExerciseDef {
        name: "Band Lateral Monster Walks",
        muscle: "Outer Glutes & Hips (Elastic)",
        cue: "Quarter-squat stance, step laterally keeping band taut",
        pose: AnimePose::HighKnees,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER | F_CARDIO,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Elastic,
    },
    ExerciseDef {
        name: "Elastic Band Chest / Row Pull",
        muscle: "Back & Arms (Elastic)",
        cue: "Pin band under foot or hold ends, squeeze mid-back",
        pose: AnimePose::BandPull,
        min_intensity: Intensity::Moderate,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Standing,
        equip: EquipReq::Elastic,
    },
    ExerciseDef {
        name: "Banded Glute Bridges",
        muscle: "Glutes & Hip Abductors (Elastic, Mat)",
        cue: "Press knees gently apart against band as hips rise",
        pose: AnimePose::GluteBridge,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER | F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::Elastic,
    },
    ExerciseDef {
        name: "Seated Elastic Band Rows",
        muscle: "Upper Back & Biceps (Elastic, Mat)",
        cue: "Loop band around feet and row elbows past ribs",
        pose: AnimePose::BandPull,
        min_intensity: Intensity::Gentle,
        focus_mask: F_UPPER_CORE,
        env: EnvironmentTag::Mat,
        equip: EquipReq::Elastic,
    },

    // ==================== OUTDOORS (WALK / RUN) ====================
    ExerciseDef {
        name: "Brisk Power Walk",
        muscle: "Aerobic Base & Hips",
        cue: "Stand tall, swing bent arms and roll smoothly heel-to-toe",
        pose: AnimePose::OutdoorWalk,
        min_intensity: Intensity::Gentle,
        focus_mask: F_ALL,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Uphill / Fast Stride Walk",
        muscle: "Glutes, Calves & Endurance",
        cue: "Quick compact steps and strong backward arm drive",
        pose: AnimePose::OutdoorWalk,
        min_intensity: Intensity::Gentle,
        focus_mask: F_ALL,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Outdoor Walking Lunges",
        muscle: "Quads & Glutes",
        cue: "Smooth rhythmic forward strides along the path",
        pose: AnimePose::Lunge,
        min_intensity: Intensity::Gentle,
        focus_mask: F_LOWER | F_ALL,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Easy Conversational Jog",
        muscle: "Cardio Endurance",
        cue: "Relaxed shoulders, light quiet footfalls mid-foot",
        pose: AnimePose::OutdoorRun,
        min_intensity: Intensity::Moderate,
        focus_mask: F_ALL,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Tempo Run Interval",
        muscle: "Speed Endurance & Heart",
        cue: "Hold a strong crisp cadence you can sustain smoothly",
        pose: AnimePose::OutdoorRun,
        min_intensity: Intensity::Moderate,
        focus_mask: F_ALL,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "Fast Stride Surges",
        muscle: "VO2 Max & Leg Power",
        cue: "Sprint smoothly at 85% effort with relaxed face and hands",
        pose: AnimePose::OutdoorRun,
        min_intensity: Intensity::Intense,
        focus_mask: F_CARDIO | F_ALL,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
    ExerciseDef {
        name: "High-Knee Skip Drill",
        muscle: "Running Mechanics & Power",
        cue: "Pop off toes with lively bouncy knee lift",
        pose: AnimePose::HighKnees,
        min_intensity: Intensity::Moderate,
        focus_mask: F_CARDIO | F_LOWER,
        env: EnvironmentTag::Outdoor,
        equip: EquipReq::None,
    },
];

#[derive(Debug, Clone)]
pub struct WorkoutStep {
    pub kind: StepKind,
    pub name: String,
    pub muscle: String,
    pub cue: String,
    pub pose: AnimePose,
    pub duration_secs: u16,
    pub round: u16,
    pub total_rounds: u16,
}

/// Optional smart daily variation when base focus is `FullBody`.
pub fn focus_for_weekday(base: Focus, weekday: usize) -> Focus {
    if base != Focus::FullBody {
        return base;
    }
    match weekday % 5 {
        0 => Focus::FullBody,
        1 => Focus::CardioHiit,
        2 => Focus::UpperCore,
        3 => Focus::LowerBody,
        _ => Focus::FullBody,
    }
}

fn env_allowed(mode: SessionMode, env: EnvironmentTag) -> bool {
    match mode {
        SessionMode::IndoorAll => env != EnvironmentTag::Outdoor,
        SessionMode::IndoorStanding => env == EnvironmentTag::Standing,
        SessionMode::IndoorMat => env == EnvironmentTag::Mat,
        SessionMode::OutdoorWalkRun => env == EnvironmentTag::Outdoor,
    }
}

fn equip_allowed(cfg: &PineFitConfig, req: EquipReq) -> bool {
    match req {
        EquipReq::None => true,
        EquipReq::Weights => cfg.has_weights,
        EquipReq::Elastic => cfg.has_elastic,
    }
}

pub fn generate_workout_for_focus(cfg: &PineFitConfig, focus: Focus) -> Vec<WorkoutStep> {
    let target_total_secs = (cfg.duration_mins.clamp(3, 60) as usize) * 60;
    let work_s = cfg.work_secs.clamp(10, 120);
    let rest_s = cfg.rest_secs.clamp(5, 60);

    // Stretch & Mobility mode adapts cleanly to the chosen indoor/outdoor environment
    if focus == Focus::StretchMobility {
        return generate_mobility_workout(cfg.session_mode, target_total_secs);
    }

    let want_mask = match focus {
        Focus::FullBody => F_ALL,
        Focus::CardioHiit => F_CARDIO,
        Focus::UpperCore => F_UPPER_CORE,
        Focus::LowerBody => F_LOWER,
        Focus::StretchMobility => F_ALL,
    };

    let mut body_pool: Vec<&ExerciseDef> = EXERCISES
        .iter()
        .filter(|e| env_allowed(cfg.session_mode, e.env))
        .filter(|e| equip_allowed(cfg, e.equip))
        .filter(|e| e.min_intensity <= cfg.intensity)
        .filter(|e| (e.focus_mask & want_mask) != 0)
        .collect();

    // Relax focus filter within the selected environment if too narrow (e.g. Mat + LowerBody)
    if body_pool.len() < 3 {
        body_pool = EXERCISES
            .iter()
            .filter(|e| env_allowed(cfg.session_mode, e.env))
            .filter(|e| equip_allowed(cfg, e.equip))
            .filter(|e| e.min_intensity <= cfg.intensity)
            .collect();
    }
    if body_pool.is_empty() {
        body_pool = EXERCISES
            .iter()
            .filter(|e| env_allowed(cfg.session_mode, e.env) && e.equip == EquipReq::None)
            .collect();
    }

    // Rotate starting position per completed session and prioritize mixing enabled gear moves
    let eq_pool: Vec<&ExerciseDef> = body_pool
        .iter()
        .copied()
        .filter(|e| e.equip != EquipReq::None)
        .collect();
    let bw_pool: Vec<&ExerciseDef> = body_pool
        .iter()
        .copied()
        .filter(|e| e.equip == EquipReq::None)
        .collect();

    let mut pool: Vec<&ExerciseDef> = Vec::with_capacity(body_pool.len());
    if !eq_pool.is_empty() && !bw_pool.is_empty() {
        let eq_rot = (cfg.total_sessions_done as usize) % eq_pool.len();
        let bw_rot = (cfg.total_sessions_done as usize) % bw_pool.len();
        let max_len = eq_pool.len().max(bw_pool.len());
        for i in 0..max_len {
            if i < eq_pool.len() {
                pool.push(eq_pool[(i + eq_rot) % eq_pool.len()]);
            }
            if i < bw_pool.len() {
                pool.push(bw_pool[(i + bw_rot) % bw_pool.len()]);
            }
        }
    } else if !body_pool.is_empty() {
        let rot = (cfg.total_sessions_done as usize) % body_pool.len();
        for i in 0..body_pool.len() {
            pool.push(body_pool[(i + rot) % body_pool.len()]);
        }
    }

    let mut steps = Vec::new();
    let warmup_secs = if target_total_secs <= 300 { 25 } else { 35 };
    let cooldown_secs = if target_total_secs <= 300 { 30 } else { 45 };

    // Environment-matched Warm-up (2 moves)
    let (w1, w2) = match cfg.session_mode {
        SessionMode::OutdoorWalkRun => (
            ("Easy Warm-Up Stroll", "Ankles & Hips Warm-Up", "Relaxed brisk pace to warm joints", AnimePose::OutdoorWalk),
            ("Light Stride Prep & Arm Swings", "Cardio Readiness", "Open chest and wake up calves", AnimePose::OutdoorWalk),
        ),
        SessionMode::IndoorMat => (
            ("Cat-Cow Spine Warm-Up", "Spine & Shoulders", "Inhale arch gently, exhale round back", AnimePose::Stretch),
            ("Glute Bridge Activation", "Glutes & Core", "Smooth slow lifts to wake posterior chain", AnimePose::GluteBridge),
        ),
        SessionMode::IndoorStanding | SessionMode::IndoorAll => (
            ("Easy March & Arm Circles", "Shoulders & Hips Warm-Up", "Loosen joints and breathe rhythmically", AnimePose::HighKnees),
            ("Light Jumping Jacks", "Cardio Activation", "Soft bounce to wake up calves and shoulders", AnimePose::JumpingJacks),
        ),
    };
    for (name, muscle, cue, pose) in [w1, w2] {
        steps.push(WorkoutStep {
            kind: StepKind::Warmup,
            name: name.to_string(),
            muscle: muscle.to_string(),
            cue: cue.to_string(),
            pose,
            duration_secs: warmup_secs,
            round: 1,
            total_rounds: 1,
        });
    }

    let fixed_overhead = (warmup_secs as usize) * 2 + (cooldown_secs as usize) * 2;
    let main_budget = target_total_secs.saturating_sub(fixed_overhead).max(work_s as usize);

    let block_secs = (work_s + rest_s) as usize;
    let num_work_blocks = ((main_budget + block_secs / 2) / block_secs).max(1);
    let circuit_len = pool.len().clamp(3, 6);
    let total_rounds = ((num_work_blocks + circuit_len - 1) / circuit_len).max(1) as u16;

    for idx in 0..num_work_blocks {
        let def = pool[idx % pool.len()];
        let round = (idx / circuit_len) as u16 + 1;
        steps.push(WorkoutStep {
            kind: StepKind::Work,
            name: def.name.to_string(),
            muscle: def.muscle.to_string(),
            cue: def.cue.to_string(),
            pose: def.pose,
            duration_secs: work_s,
            round,
            total_rounds,
        });

        let next_name = if idx + 1 < num_work_blocks {
            pool[(idx + 1) % pool.len()].name
        } else {
            "Cool-Down Stretch"
        };
        let (rest_name, rest_cue, rest_pose) = if cfg.session_mode == SessionMode::OutdoorWalkRun {
            ("Easy Recovery Walk", "Catch your breath with a gentle relaxed walk", AnimePose::OutdoorWalk)
        } else {
            ("Active Recovery Rest", "Shake out limbs and take slow nasal breaths", AnimePose::Rest)
        };
        steps.push(WorkoutStep {
            kind: StepKind::Rest,
            name: rest_name.to_string(),
            muscle: format!("Next: {next_name}"),
            cue: rest_cue.to_string(),
            pose: rest_pose,
            duration_secs: rest_s,
            round,
            total_rounds,
        });
    }

    // Environment-matched Cool-down (2 stretches)
    let (c1, c2) = match cfg.session_mode {
        SessionMode::OutdoorWalkRun => (
            ("Cool-Down Easy Stroll", "Heart Rate Recovery", "Slow pace down and deepen exhales", AnimePose::OutdoorWalk),
            ("Standing Quad & Calf Stretch", "Legs Recovery", "Gently stretch calves and front thighs", AnimePose::Stretch),
        ),
        SessionMode::IndoorMat => (
            ("Child's Pose & Spine Release", "Lower Back & Shoulders", "Sink hips toward heels and breathe slowly", AnimePose::Stretch),
            ("Seated Hamstring & Chest Breath", "Recovery & Posture", "4-second inhale, 6-second exhale", AnimePose::Stretch),
        ),
        SessionMode::IndoorStanding | SessionMode::IndoorAll => (
            ("Standing Side Reach & Fold", "Back & Hamstrings", "Lengthen ribs smoothly on every breath", AnimePose::Stretch),
            ("Deep Chest Open & Breath", "Recovery & Posture", "Slow 4-second inhale, 6-second exhale", AnimePose::Stretch),
        ),
    };
    for (name, muscle, cue, pose) in [c1, c2] {
        steps.push(WorkoutStep {
            kind: StepKind::Cooldown,
            name: name.to_string(),
            muscle: muscle.to_string(),
            cue: cue.to_string(),
            pose,
            duration_secs: cooldown_secs,
            round: 1,
            total_rounds: 1,
        });
    }

    steps
}

fn generate_mobility_workout(mode: SessionMode, target_total_secs: usize) -> Vec<WorkoutStep> {
    let flows: &[(&str, &str, &str, AnimePose)] = match mode {
        SessionMode::OutdoorWalkRun => &[
            ("Gentle Mindful Stroll", "Posture & Breath", "Relax shoulders and match steps to calm breaths", AnimePose::OutdoorWalk),
            ("Standing Side Reach Walk", "Ribs & Shoulders", "Easy pace with smooth overhead side bends", AnimePose::Stretch),
            ("Walking Lunge Hip Opener", "Hip Flexors", "Long unhurried steps with lifted chest", AnimePose::Lunge),
            ("Ankle & Calf Mobility Pause", "Calves & Ankles", "Slow heel raises and ankle circles", AnimePose::CalfRaise),
        ],
        SessionMode::IndoorMat => &[
            ("Cat-Cow Spine Flow", "Spine Mobility", "Arch and round gently with steady breaths", AnimePose::Stretch),
            ("Gentle Glute Bridge", "Lower Back & Glutes", "Roll spine up and down one vertebra at a time", AnimePose::GluteBridge),
            ("Low Superman Hold", "Upper Back Posture", "Gentle thoracic lift with long neck", AnimePose::Superman),
            ("Child's Pose & Hamstring Stretch", "Back & Hamstrings", "Soften neck and lengthen exhales", AnimePose::Stretch),
        ],
        SessionMode::IndoorStanding | SessionMode::IndoorAll => &[
            ("Neck Rolls & Shoulder Open", "Upper Back & Neck", "Slow circles, drop shoulders away from ears", AnimePose::Stretch),
            ("Deep Hip Lunge Opener", "Hip Flexors", "Sink softly forward, chest lifted", AnimePose::Lunge),
            ("Easy Bodyweight Squat Hold", "Hips & Ankles", "Comfortable depth, gently shift side to side", AnimePose::Squat),
            ("Standing Calf & Side Stretch", "Calves & Ribs", "Slow controlled heel lifts and side bends", AnimePose::CalfRaise),
        ],
    };

    let step_secs: u16 = 45;
    let count = (target_total_secs / (step_secs as usize)).max(4);
    let mut steps = Vec::with_capacity(count);
    for i in 0..count {
        let (name, muscle, cue, pose) = flows[i % flows.len()];
        steps.push(WorkoutStep {
            kind: StepKind::Cooldown,
            name: name.to_string(),
            muscle: muscle.to_string(),
            cue: cue.to_string(),
            pose,
            duration_secs: step_secs,
            round: 1,
            total_rounds: 1,
        });
    }
    steps
}

pub fn total_workout_secs(steps: &[WorkoutStep]) -> u32 {
    steps.iter().map(|s| s.duration_secs as u32).sum()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn generates_no_equipment_routine_near_requested_duration() {
        let mut cfg = PineFitConfig::default();
        cfg.duration_mins = 10;
        cfg.work_secs = 40;
        cfg.rest_secs = 20;
        for intensity in [Intensity::Gentle, Intensity::Moderate, Intensity::Intense] {
            cfg.intensity = intensity;
            let steps = generate_workout_for_focus(&cfg, cfg.focus);
            assert!(steps.len() >= 6);
            let total = total_workout_secs(&steps) as i32;
            let diff = (total - 600).abs();
            assert!(diff <= 65, "Duration drift too high ({total}s) for {intensity:?}");
            // Zero equipment exercises when toggles are off
            assert!(!steps.iter().any(|s| {
                s.muscle.contains("Weights") || s.muscle.contains("Elastic")
            }));
        }
    }

    #[test]
    fn respects_indoor_standing_mat_outdoor_and_equipment_options() {
        let mut cfg = PineFitConfig::default();
        cfg.duration_mins = 10;

        // 1. Standing Only excludes floor poses (Plank, PushUp, Crunch, GluteBridge, Burpee)
        cfg.session_mode = SessionMode::IndoorStanding;
        let standing = generate_workout_for_focus(&cfg, Focus::FullBody);
        assert!(!standing.iter().any(|s| matches!(
            s.pose,
            AnimePose::Plank | AnimePose::Crunch | AnimePose::GluteBridge | AnimePose::OutdoorRun
        )));

        // 2. Mat Only builds floor/mat movements
        cfg.session_mode = SessionMode::IndoorMat;
        let mat = generate_workout_for_focus(&cfg, Focus::FullBody);
        assert!(mat.iter().any(|s| matches!(
            s.pose,
            AnimePose::PushUp | AnimePose::Plank | AnimePose::Crunch | AnimePose::GluteBridge | AnimePose::Superman
        )));

        // 3. Outdoors builds walking/running intervals
        cfg.session_mode = SessionMode::OutdoorWalkRun;
        let outdoor = generate_workout_for_focus(&cfg, Focus::FullBody);
        assert!(outdoor.iter().any(|s| matches!(s.pose, AnimePose::OutdoorWalk | AnimePose::OutdoorRun)));

        // 4. Enabling optional weights & elastic adds geared exercises indoors
        cfg.session_mode = SessionMode::IndoorAll;
        cfg.has_weights = true;
        cfg.has_elastic = true;
        let geared = generate_workout_for_focus(&cfg, Focus::FullBody);
        assert!(geared.iter().any(|s| s.muscle.contains("Weights") || s.muscle.contains("Elastic")));
    }

    #[test]
    fn gentle_mode_excludes_burpees_and_jump_squats() {
        let mut cfg = PineFitConfig::default();
        cfg.intensity = Intensity::Gentle;
        cfg.focus = Focus::CardioHiit;
        let steps = generate_workout_for_focus(&cfg, cfg.focus);
        assert!(!steps.iter().any(|s| s.pose == AnimePose::Burpee || s.pose == AnimePose::JumpSquat));
    }
}
