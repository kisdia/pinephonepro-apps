//! Curated catalog of 24 balanced RSS/Atom news feeds with bias and ownership metadata.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BiasRating {
    Left,
    LeanLeft,
    Center,
    LeanRight,
    Right,
}

impl BiasRating {
    pub fn short_label(self) -> &'static str {
        match self {
            Self::Left => "Left",
            Self::LeanLeft => "Lean Left",
            Self::Center => "Center",
            Self::LeanRight => "Lean Right",
            Self::Right => "Right",
        }
    }

    pub fn css_class(self) -> &'static str {
        match self {
            Self::Left => "pinenews-bias-left",
            Self::LeanLeft => "pinenews-bias-lean-left",
            Self::Center => "pinenews-bias-center",
            Self::LeanRight => "pinenews-bias-lean-right",
            Self::Right => "pinenews-bias-right",
        }
    }

    /// Coarse 3-bucket grouping: 0 = Left side, 1 = Center, 2 = Right side.
    pub fn bucket(self) -> usize {
        match self {
            Self::Left | Self::LeanLeft => 0,
            Self::Center => 1,
            Self::LeanRight | Self::Right => 2,
        }
    }

    pub fn exact_index(self) -> usize {
        match self {
            Self::Left => 0,
            Self::LeanLeft => 1,
            Self::Center => 2,
            Self::LeanRight => 3,
            Self::Right => 4,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OwnershipKind {
    Public,
    Nonprofit,
    Corporate,
    PrivateBillionaire,
    StateFunded,
}

impl OwnershipKind {
    pub fn label(self) -> &'static str {
        match self {
            Self::Public => "Public Broadcaster",
            Self::Nonprofit => "Nonprofit / Trust",
            Self::Corporate => "Corporate Media",
            Self::PrivateBillionaire => "Private / Billionaire",
            Self::StateFunded => "State-Funded",
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct SourceMeta {
    pub id: &'static str,
    pub name: &'static str,
    pub feed_url: &'static str,
    pub bias: BiasRating,
    pub owner: &'static str,
    pub ownership_kind: OwnershipKind,
    pub country: &'static str,
}

pub static SOURCES: &[SourceMeta] = &[
    // Left (4)
    SourceMeta {
        id: "jacobin",
        name: "Jacobin",
        feed_url: "https://jacobin.com/feed/",
        bias: BiasRating::Left,
        owner: "Independent / Reader-Funded",
        ownership_kind: OwnershipKind::Nonprofit,
        country: "US",
    },
    SourceMeta {
        id: "mother_jones",
        name: "Mother Jones",
        feed_url: "https://www.motherjones.com/feed/",
        bias: BiasRating::Left,
        owner: "Foundation for National Progress",
        ownership_kind: OwnershipKind::Nonprofit,
        country: "US",
    },
    SourceMeta {
        id: "intercept",
        name: "The Intercept",
        feed_url: "https://theintercept.com/feed/?rss",
        bias: BiasRating::Left,
        owner: "First Look Institute",
        ownership_kind: OwnershipKind::Nonprofit,
        country: "US",
    },
    SourceMeta {
        id: "vox",
        name: "Vox",
        feed_url: "https://www.vox.com/rss/index.xml",
        bias: BiasRating::Left,
        owner: "Vox Media (Penske & NBCUniversal)",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    // Lean Left (6)
    SourceMeta {
        id: "guardian",
        name: "The Guardian",
        feed_url: "https://www.theguardian.com/world/rss",
        bias: BiasRating::LeanLeft,
        owner: "Scott Trust Limited",
        ownership_kind: OwnershipKind::Nonprofit,
        country: "UK",
    },
    SourceMeta {
        id: "nyt",
        name: "New York Times",
        feed_url: "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
        bias: BiasRating::LeanLeft,
        owner: "NYT Co. (Sulzberger Trust)",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "npr",
        name: "NPR",
        feed_url: "https://feeds.npr.org/1001/rss.xml",
        bias: BiasRating::LeanLeft,
        owner: "Public Radio / Member Stations",
        ownership_kind: OwnershipKind::Public,
        country: "US",
    },
    SourceMeta {
        id: "abc",
        name: "ABC News",
        feed_url: "https://abcnews.go.com/abcnews/topstories",
        bias: BiasRating::LeanLeft,
        owner: "The Walt Disney Company",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "cbs",
        name: "CBS News",
        feed_url: "https://www.cbsnews.com/latest/rss/world",
        bias: BiasRating::LeanLeft,
        owner: "Paramount Skydance",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "aljazeera",
        name: "Al Jazeera",
        feed_url: "https://www.aljazeera.com/xml/rss/all.xml",
        bias: BiasRating::LeanLeft,
        owner: "Al Jazeera Media Network (Qatar)",
        ownership_kind: OwnershipKind::StateFunded,
        country: "QA",
    },
    // Center (6)
    SourceMeta {
        id: "bbc",
        name: "BBC News",
        feed_url: "https://feeds.bbci.co.uk/news/world/rss.xml",
        bias: BiasRating::Center,
        owner: "British Broadcasting Corp.",
        ownership_kind: OwnershipKind::Public,
        country: "UK",
    },
    SourceMeta {
        id: "dw",
        name: "DW",
        feed_url: "https://rss.dw.com/rdf/rss-en-world",
        bias: BiasRating::Center,
        owner: "Deutsche Welle (Germany)",
        ownership_kind: OwnershipKind::Public,
        country: "DE",
    },
    SourceMeta {
        id: "france24",
        name: "France 24",
        feed_url: "https://www.france24.com/en/rss",
        bias: BiasRating::Center,
        owner: "France Médias Monde",
        ownership_kind: OwnershipKind::Public,
        country: "FR",
    },
    SourceMeta {
        id: "the_hill",
        name: "The Hill",
        feed_url: "https://thehill.com/feed/",
        bias: BiasRating::Center,
        owner: "Nexstar Media Group",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "sky",
        name: "Sky News",
        feed_url: "https://feeds.skynews.com/feeds/rss/world.xml",
        bias: BiasRating::Center,
        owner: "Comcast Corporation",
        ownership_kind: OwnershipKind::Corporate,
        country: "UK",
    },
    SourceMeta {
        id: "ft",
        name: "Financial Times",
        feed_url: "https://www.ft.com/rss/home",
        bias: BiasRating::Center,
        owner: "Nikkei Inc.",
        ownership_kind: OwnershipKind::Corporate,
        country: "UK",
    },
    // Lean Right (4)
    SourceMeta {
        id: "wsj",
        name: "Wall Street Journal",
        feed_url: "https://feeds.content.dowjones.io/public/rss/RSSWorldNews",
        bias: BiasRating::LeanRight,
        owner: "News Corp / Murdoch Family",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "nypost",
        name: "New York Post",
        feed_url: "https://nypost.com/feed/",
        bias: BiasRating::LeanRight,
        owner: "News Corp / Murdoch Family",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "reason",
        name: "Reason",
        feed_url: "https://reason.com/feed/",
        bias: BiasRating::LeanRight,
        owner: "Reason Foundation",
        ownership_kind: OwnershipKind::Nonprofit,
        country: "US",
    },
    SourceMeta {
        id: "wash_examiner",
        name: "Washington Examiner",
        feed_url: "https://www.washingtonexaminer.com/feed",
        bias: BiasRating::LeanRight,
        owner: "Clarity Media / Philip Anschutz",
        ownership_kind: OwnershipKind::PrivateBillionaire,
        country: "US",
    },
    // Right (4)
    SourceMeta {
        id: "fox",
        name: "Fox News",
        feed_url: "https://moxie.foxnews.com/google-publisher/world.xml",
        bias: BiasRating::Right,
        owner: "Fox Corp / Murdoch Family",
        ownership_kind: OwnershipKind::Corporate,
        country: "US",
    },
    SourceMeta {
        id: "natreview",
        name: "National Review",
        feed_url: "https://www.nationalreview.com/feed/",
        bias: BiasRating::Right,
        owner: "National Review Institute",
        ownership_kind: OwnershipKind::Nonprofit,
        country: "US",
    },
    SourceMeta {
        id: "dailywire",
        name: "The Daily Wire",
        feed_url: "https://www.dailywire.com/feeds/rss.xml",
        bias: BiasRating::Right,
        owner: "Daily Wire / Private Media",
        ownership_kind: OwnershipKind::PrivateBillionaire,
        country: "US",
    },
    SourceMeta {
        id: "breitbart",
        name: "Breitbart",
        feed_url: "https://feeds.feedburner.com/breitbart",
        bias: BiasRating::Right,
        owner: "Breitbart News / Mercer-backed",
        ownership_kind: OwnershipKind::PrivateBillionaire,
        country: "US",
    },
];

pub fn find_source(id: &str) -> Option<&'static SourceMeta> {
    SOURCES.iter().find(|s| s.id == id)
}
