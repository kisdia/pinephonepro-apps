//! Deterministic SplitMix64 PRNG so every peer derives identical worlds.

#[derive(Clone, Debug)]
pub struct SplitMix64 {
    state: u64,
}

impl SplitMix64 {
    pub fn new(seed: u64) -> Self {
        Self { state: seed ^ 0x9E37_79B9_7F4A_7C15 }
    }

    pub fn from_coords(genesis: u64, a: i64, b: i64, salt: u64) -> Self {
        let mixed = genesis
            ^ (a as u64).wrapping_mul(0xBF58_476D_1CE4_E5B9)
            ^ (b as u64).wrapping_mul(0x94D0_49BB_1331_11EB)
            ^ salt.wrapping_mul(0xD6E8_FEB8_6659_FD93);
        Self::new(mixed)
    }

    pub fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    pub fn gen_range(&mut self, low: u64, high_exclusive: u64) -> u64 {
        if high_exclusive <= low {
            return low;
        }
        low + (self.next_u64() % (high_exclusive - low))
    }

    pub fn chance(&mut self, numerator: u64, denominator: u64) -> bool {
        if denominator == 0 {
            return false;
        }
        (self.next_u64() % denominator) < numerator
    }

    pub fn fork(&mut self, salt: u64) -> Self {
        Self::new(self.next_u64() ^ salt)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deterministic_sequence() {
        let mut a = SplitMix64::from_coords(42, -3, 7, 99);
        let mut b = SplitMix64::from_coords(42, -3, 7, 99);
        for _ in 0..32 {
            assert_eq!(a.next_u64(), b.next_u64());
        }
    }
}
