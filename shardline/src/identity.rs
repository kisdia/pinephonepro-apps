//! Local Ed25519 player identity for cryptographically signed Phase 2 P2P events.

use std::fs;
use std::path::Path;

use ed25519_dalek::{Signature, Signer, SigningKey, Verifier, VerifyingKey};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Clone, Debug, Serialize, Deserialize)]
struct IdentityDisk {
    secret_hex: String,
    pubkey_hex: String,
    player_id: String,
}

#[derive(Clone)]
pub struct PlayerIdentity {
    pub secret_bytes: [u8; 32],
    pub pubkey_hex: String,
    pub player_id: String,
}

impl std::fmt::Debug for PlayerIdentity {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PlayerIdentity")
            .field("player_id", &self.player_id)
            .field("pubkey_hex", &self.pubkey_hex)
            .finish()
    }
}

pub fn encode_hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    out
}

pub fn decode_hex(s: &str) -> Option<Vec<u8>> {
    let s = s.trim();
    if s.len() % 2 != 0 {
        return None;
    }
    let mut out = Vec::with_capacity(s.len() / 2);
    let bytes = s.as_bytes();
    for i in (0..bytes.len()).step_by(2) {
        let pair = std::str::from_utf8(&bytes[i..i + 2]).ok()?;
        let val = u8::from_str_radix(pair, 16).ok()?;
        out.push(val);
    }
    Some(out)
}

impl PlayerIdentity {
    pub fn generate_random() -> Self {
        let mut secret = [0u8; 32];
        if getrandom::getrandom(&mut secret).is_err() {
            let nanos = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(1);
            let mut h = Sha256::new();
            h.update(nanos.to_le_bytes());
            h.update(std::process::id().to_le_bytes());
            secret.copy_from_slice(&h.finalize());
        }
        Self::from_secret(secret)
    }

    pub fn from_secret(secret_bytes: [u8; 32]) -> Self {
        let sk = SigningKey::from_bytes(&secret_bytes);
        let vk = sk.verifying_key();
        let pubkey_hex = encode_hex(vk.as_bytes());
        let mut h = Sha256::new();
        h.update(vk.as_bytes());
        let d = h.finalize();
        let player_id = format!("did:shard:{}", encode_hex(&d[..8]));
        Self {
            secret_bytes,
            pubkey_hex,
            player_id,
        }
    }

    pub fn from_seed_label(label: &str) -> Self {
        let mut h = Sha256::new();
        h.update(label.as_bytes());
        let mut secret = [0u8; 32];
        secret.copy_from_slice(&h.finalize());
        Self::from_secret(secret)
    }

    pub fn sign_bytes(&self, msg: &[u8]) -> String {
        let sk = SigningKey::from_bytes(&self.secret_bytes);
        let sig: Signature = sk.sign(msg);
        encode_hex(&sig.to_bytes())
    }

    pub fn sign_text(&self, msg: &str) -> String {
        self.sign_bytes(msg.as_bytes())
    }
}

pub fn verify_signature(pubkey_hex: &str, msg: &[u8], sig_hex: &str) -> bool {
    let Some(pk_vec) = decode_hex(pubkey_hex) else {
        return false;
    };
    let Some(sig_vec) = decode_hex(sig_hex) else {
        return false;
    };
    let Ok(pk_arr): Result<[u8; 32], _> = pk_vec.try_into() else {
        return false;
    };
    let Ok(sig_arr): Result<[u8; 64], _> = sig_vec.try_into() else {
        return false;
    };
    let Ok(vk) = VerifyingKey::from_bytes(&pk_arr) else {
        return false;
    };
    let sig = Signature::from_bytes(&sig_arr);
    vk.verify(msg, &sig).is_ok()
}

pub fn load_or_create_identity(dir: &Path) -> PlayerIdentity {
    let path = dir.join("identity.json");
    if let Ok(raw) = fs::read_to_string(&path) {
        if let Ok(disk) = serde_json::from_str::<IdentityDisk>(&raw) {
            if let Some(sec_vec) = decode_hex(&disk.secret_hex) {
                if let Ok(sec_arr) = <[u8; 32]>::try_from(sec_vec) {
                    return PlayerIdentity::from_secret(sec_arr);
                }
            }
        }
    }
    let id = PlayerIdentity::generate_random();
    let _ = save_identity(&id, dir);
    id
}

pub fn save_identity(identity: &PlayerIdentity, dir: &Path) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| format!("create_dir_all: {e}"))?;
    let path = dir.join("identity.json");
    let tmp = dir.join("identity.json.tmp");
    let disk = IdentityDisk {
        secret_hex: encode_hex(&identity.secret_bytes),
        pubkey_hex: identity.pubkey_hex.clone(),
        player_id: identity.player_id.clone(),
    };
    let json = serde_json::to_string_pretty(&disk).map_err(|e| format!("serialize id: {e}"))?;
    fs::write(&tmp, json).map_err(|e| format!("write id tmp: {e}"))?;
    fs::rename(&tmp, &path).map_err(|e| format!("rename id: {e}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ed25519_sign_and_tamper_detection() {
        let id = PlayerIdentity::from_seed_label("test-pioneer-alpha");
        assert!(id.player_id.starts_with("did:shard:"));
        let msg = b"sector:0:0|event:terraform";
        let sig = id.sign_bytes(msg);
        assert!(verify_signature(&id.pubkey_hex, msg, &sig));
        assert!(!verify_signature(&id.pubkey_hex, b"sector:0:0|event:tampered", &sig));
    }
}
