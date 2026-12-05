//! AEAD vault encryption (PBKDF2-HMAC-SHA256 + RFC 8439 ChaCha20-Poly1305), RFC 6238 TOTP,
//! CSPRNG password generation, and constant-time utilities for PineContacts.

use getrandom::getrandom;
use sha2::{Digest, Sha256};

const VAULT_MAGIC: &[u8; 8] = b"PCVAULT1";
const PBKDF2_ITERS: u32 = 100_000;

fn zeroize(buf: &mut [u8]) {
    for b in buf.iter_mut() {
        unsafe {
            std::ptr::write_volatile(b, 0);
        }
    }
    std::sync::atomic::compiler_fence(std::sync::atomic::Ordering::SeqCst);
}

fn ct_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

pub fn hmac_sha256(key: &[u8], data: &[u8]) -> [u8; 32] {
    let mut k_block = [0u8; 64];
    if key.len() > 64 {
        let h = Sha256::digest(key);
        k_block[..32].copy_from_slice(&h);
    } else {
        k_block[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5cu8; 64];
    for i in 0..64 {
        ipad[i] ^= k_block[i];
        opad[i] ^= k_block[i];
    }
    let mut inner = Sha256::new();
    inner.update(ipad);
    inner.update(data);
    let inner_hash = inner.finalize();

    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(inner_hash);
    let out_hash = outer.finalize();

    let mut out = [0u8; 32];
    out.copy_from_slice(&out_hash);
    zeroize(&mut k_block);
    out
}

pub fn pbkdf2_hmac_sha256(password: &[u8], salt: &[u8], iterations: u32) -> [u8; 32] {
    let mut msg = Vec::with_capacity(salt.len() + 4);
    msg.extend_from_slice(salt);
    msg.extend_from_slice(&1u32.to_be_bytes());
    let mut u = hmac_sha256(password, &msg);
    let mut t = u;
    for _ in 1..iterations {
        u = hmac_sha256(password, &u);
        for i in 0..32 {
            t[i] ^= u[i];
        }
    }
    zeroize(&mut u);
    t
}

#[inline]
fn qr(s: &mut [u32; 16], a: usize, b: usize, c: usize, d: usize) {
    s[a] = s[a].wrapping_add(s[b]);
    s[d] ^= s[a];
    s[d] = s[d].rotate_left(16);

    s[c] = s[c].wrapping_add(s[d]);
    s[b] ^= s[c];
    s[b] = s[b].rotate_left(12);

    s[a] = s[a].wrapping_add(s[b]);
    s[d] ^= s[a];
    s[d] = s[d].rotate_left(8);

    s[c] = s[c].wrapping_add(s[d]);
    s[b] ^= s[c];
    s[b] = s[b].rotate_left(7);
}

fn le_u32(b: &[u8]) -> u32 {
    u32::from_le_bytes([b[0], b[1], b[2], b[3]])
}

pub fn chacha20_block(key: &[u8; 32], counter: u32, nonce: &[u8; 12]) -> [u8; 64] {
    let init = [
        0x6170_7865,
        0x3320_646e,
        0x7962_2d32,
        0x6b20_6574,
        le_u32(&key[0..4]),
        le_u32(&key[4..8]),
        le_u32(&key[8..12]),
        le_u32(&key[12..16]),
        le_u32(&key[16..20]),
        le_u32(&key[20..24]),
        le_u32(&key[24..28]),
        le_u32(&key[28..32]),
        counter,
        le_u32(&nonce[0..4]),
        le_u32(&nonce[4..8]),
        le_u32(&nonce[8..12]),
    ];
    let mut state = init;
    for _ in 0..10 {
        qr(&mut state, 0, 4, 8, 12);
        qr(&mut state, 1, 5, 9, 13);
        qr(&mut state, 2, 6, 10, 14);
        qr(&mut state, 3, 7, 11, 15);
        qr(&mut state, 0, 5, 10, 15);
        qr(&mut state, 1, 6, 11, 12);
        qr(&mut state, 2, 7, 8, 13);
        qr(&mut state, 3, 4, 9, 14);
    }
    let mut out = [0u8; 64];
    for i in 0..16 {
        let w = state[i].wrapping_add(init[i]).to_le_bytes();
        out[i * 4..i * 4 + 4].copy_from_slice(&w);
    }
    out
}

fn chacha20_xor(key: &[u8; 32], init_counter: u32, nonce: &[u8; 12], data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    let mut counter = init_counter;
    for chunk in data.chunks(64) {
        let ks = chacha20_block(key, counter, nonce);
        for (b, k) in chunk.iter().zip(ks.iter()) {
            out.push(b ^ k);
        }
        counter = counter.wrapping_add(1);
    }
    out
}

/// RFC 8439 Poly1305 one-time MAC using 5x26-bit limbs.
fn poly1305_tag(one_time_key: &[u8; 32], aad: &[u8], ciphertext: &[u8]) -> [u8; 16] {
    let r0 = (le_u32(&one_time_key[0..4]) & 0x03ff_ffff) as u64;
    let r1 = ((le_u32(&one_time_key[3..7]) >> 2) & 0x03ff_ff03) as u64;
    let r2 = ((le_u32(&one_time_key[6..10]) >> 4) & 0x03ff_c0ff) as u64;
    let r3 = ((le_u32(&one_time_key[9..13]) >> 6) & 0x03f0_3fff) as u64;
    let r4 = ((le_u32(&one_time_key[12..16]) >> 8) & 0x000f_ffff) as u64;

    let s1 = r1 * 5;
    let s2 = r2 * 5;
    let s3 = r3 * 5;
    let s4 = r4 * 5;

    let mut h0 = 0u64;
    let mut h1 = 0u64;
    let mut h2 = 0u64;
    let mut h3 = 0u64;
    let mut h4 = 0u64;

    let mut process_block = |block: &[u8], is_full: bool| {
        let mut padded = [0u8; 17];
        padded[..block.len()].copy_from_slice(block);
        if !is_full {
            padded[block.len()] = 1;
        }
        let t0 = le_u32(&padded[0..4]) as u64;
        let t1 = le_u32(&padded[4..8]) as u64;
        let t2 = le_u32(&padded[8..12]) as u64;
        let t3 = le_u32(&padded[12..16]) as u64;
        let hi_bit = if is_full { 1u64 << 24 } else { (padded[16] as u64) << 24 };

        h0 += t0 & 0x03ff_ffff;
        h1 += ((t0 >> 26) | (t1 << 6)) & 0x03ff_ffff;
        h2 += ((t1 >> 20) | (t2 << 12)) & 0x03ff_ffff;
        h3 += ((t2 >> 14) | (t3 << 18)) & 0x03ff_ffff;
        h4 += (t3 >> 8) | hi_bit;

        let d0 = h0 * r0 + h1 * s4 + h2 * s3 + h3 * s2 + h4 * s1;
        let mut d1 = h0 * r1 + h1 * r0 + h2 * s4 + h3 * s3 + h4 * s2;
        let mut d2 = h0 * r2 + h1 * r1 + h2 * r0 + h3 * s4 + h4 * s3;
        let mut d3 = h0 * r3 + h1 * r2 + h2 * r1 + h3 * r0 + h4 * s4;
        let mut d4 = h0 * r4 + h1 * r3 + h2 * r2 + h3 * r1 + h4 * r0;

        let mut c = d0 >> 26;
        h0 = d0 & 0x03ff_ffff;
        d1 += c;
        c = d1 >> 26;
        h1 = d1 & 0x03ff_ffff;
        d2 += c;
        c = d2 >> 26;
        h2 = d2 & 0x03ff_ffff;
        d3 += c;
        c = d3 >> 26;
        h3 = d3 & 0x03ff_ffff;
        d4 += c;
        c = d4 >> 26;
        h4 = d4 & 0x03ff_ffff;
        h0 += c * 5;
        c = h0 >> 26;
        h0 &= 0x03ff_ffff;
        h1 += c;
    };

    let mut feed_padded = |data: &[u8]| {
        for chunk in data.chunks(16) {
            if chunk.len() == 16 {
                process_block(chunk, true);
            } else {
                let mut blk = [0u8; 16];
                blk[..chunk.len()].copy_from_slice(chunk);
                process_block(&blk, true);
            }
        }
    };
    feed_padded(aad);
    feed_padded(ciphertext);

    let mut lens = [0u8; 16];
    lens[0..8].copy_from_slice(&(aad.len() as u64).to_le_bytes());
    lens[8..16].copy_from_slice(&(ciphertext.len() as u64).to_le_bytes());
    process_block(&lens, true);

    // Full carry & conditional subtraction mod (2^130 - 5)
    let mut c = h1 >> 26;
    h1 &= 0x03ff_ffff;
    h2 += c;
    c = h2 >> 26;
    h2 &= 0x03ff_ffff;
    h3 += c;
    c = h3 >> 26;
    h3 &= 0x03ff_ffff;
    h4 += c;
    c = h4 >> 26;
    h4 &= 0x03ff_ffff;
    h0 += c * 5;
    c = h0 >> 26;
    h0 &= 0x03ff_ffff;
    h1 += c;

    let mut g0 = h0 + 5;
    c = g0 >> 26;
    g0 &= 0x03ff_ffff;
    let mut g1 = h1 + c;
    c = g1 >> 26;
    g1 &= 0x03ff_ffff;
    let mut g2 = h2 + c;
    c = g2 >> 26;
    g2 &= 0x03ff_ffff;
    let mut g3 = h3 + c;
    c = g3 >> 26;
    g3 &= 0x03ff_ffff;
    let g4 = (h4 + c).wrapping_sub(1 << 26);

    let mask = (g4 >> 63).wrapping_sub(1);
    g0 &= mask;
    g1 &= mask;
    g2 &= mask;
    g3 &= mask;
    let nmask = !mask;
    h0 = (h0 & nmask) | g0;
    h1 = (h1 & nmask) | g1;
    h2 = (h2 & nmask) | g2;
    h3 = (h3 & nmask) | g3;

    let w0 = ((h0) | (h1 << 26)) as u32;
    let w1 = ((h1 >> 6) | (h2 << 20)) as u32;
    let w2 = ((h2 >> 12) | (h3 << 14)) as u32;
    let w3 = ((h3 >> 18) | (h4 << 8)) as u32;

    let s0 = le_u32(&one_time_key[16..20]) as u64;
    let s1 = le_u32(&one_time_key[20..24]) as u64;
    let s2 = le_u32(&one_time_key[24..28]) as u64;
    let s3 = le_u32(&one_time_key[28..32]) as u64;

    let mut f = (w0 as u64) + s0;
    let o0 = f as u32;
    f = (w1 as u64) + s1 + (f >> 32);
    let o1 = f as u32;
    f = (w2 as u64) + s2 + (f >> 32);
    let o2 = f as u32;
    f = (w3 as u64) + s3 + (f >> 32);
    let o3 = f as u32;

    let mut tag = [0u8; 16];
    tag[0..4].copy_from_slice(&o0.to_le_bytes());
    tag[4..8].copy_from_slice(&o1.to_le_bytes());
    tag[8..12].copy_from_slice(&o2.to_le_bytes());
    tag[12..16].copy_from_slice(&o3.to_le_bytes());
    tag
}

pub fn encrypt_aead(key: &[u8; 32], nonce: &[u8; 12], aad: &[u8], plaintext: &[u8]) -> (Vec<u8>, [u8; 16]) {
    let blk0 = chacha20_block(key, 0, nonce);
    let mut otk = [0u8; 32];
    otk.copy_from_slice(&blk0[..32]);
    let ct = chacha20_xor(key, 1, nonce, plaintext);
    let tag = poly1305_tag(&otk, aad, &ct);
    zeroize(&mut otk);
    (ct, tag)
}

pub fn decrypt_aead(
    key: &[u8; 32],
    nonce: &[u8; 12],
    aad: &[u8],
    ciphertext: &[u8],
    tag: &[u8; 16],
) -> Result<Vec<u8>, String> {
    let blk0 = chacha20_block(key, 0, nonce);
    let mut otk = [0u8; 32];
    otk.copy_from_slice(&blk0[..32]);
    let expected = poly1305_tag(&otk, aad, ciphertext);
    zeroize(&mut otk);
    if !ct_eq(&expected, tag) {
        return Err("Invalid master password or tampered vault".to_string());
    }
    Ok(chacha20_xor(key, 1, nonce, ciphertext))
}

fn build_vault_aad(domain: &[u8], salt: &[u8; 16], nonce: &[u8; 12]) -> Vec<u8> {
    let mut aad = Vec::with_capacity(8 + domain.len() + 28);
    aad.extend_from_slice(VAULT_MAGIC);
    aad.extend_from_slice(domain);
    aad.extend_from_slice(salt);
    aad.extend_from_slice(nonce);
    aad
}

pub fn encrypt_vault(password: &str, domain: &[u8], plaintext: &[u8]) -> Result<Vec<u8>, String> {
    if password.is_empty() {
        return Err("Master password cannot be empty".to_string());
    }
    let mut salt = [0u8; 16];
    let mut nonce = [0u8; 12];
    getrandom(&mut salt).map_err(|e| format!("CSPRNG error: {e}"))?;
    getrandom(&mut nonce).map_err(|e| format!("CSPRNG error: {e}"))?;
    let mut key = pbkdf2_hmac_sha256(password.as_bytes(), &salt, PBKDF2_ITERS);
    let aad = build_vault_aad(domain, &salt, &nonce);
    let (ct, tag) = encrypt_aead(&key, &nonce, &aad, plaintext);
    zeroize(&mut key);

    let mut out = Vec::with_capacity(8 + 16 + 12 + ct.len() + 16);
    out.extend_from_slice(VAULT_MAGIC);
    out.extend_from_slice(&salt);
    out.extend_from_slice(&nonce);
    out.extend_from_slice(&ct);
    out.extend_from_slice(&tag);
    Ok(out)
}

pub fn decrypt_vault(password: &str, domain: &[u8], blob: &[u8]) -> Result<Vec<u8>, String> {
    if blob.len() < 8 + 16 + 12 + 16 {
        return Err("Corrupted encrypted vault".to_string());
    }
    if &blob[..8] != VAULT_MAGIC {
        return Err("Unsupported vault file header".to_string());
    }
    let mut salt = [0u8; 16];
    let mut nonce = [0u8; 12];
    let mut tag = [0u8; 16];
    salt.copy_from_slice(&blob[8..24]);
    nonce.copy_from_slice(&blob[24..36]);
    let tag_start = blob.len() - 16;
    let ciphertext = &blob[36..tag_start];
    tag.copy_from_slice(&blob[tag_start..]);

    let mut key = pbkdf2_hmac_sha256(password.as_bytes(), &salt, PBKDF2_ITERS);
    let aad = build_vault_aad(domain, &salt, &nonce);
    let res = decrypt_aead(&key, &nonce, &aad, ciphertext, &tag);
    zeroize(&mut key);
    res
}

/// Pure-Rust SHA-1 (RFC 3174) exclusively for standard RFC 6238 TOTP 2FA compatibility.
fn sha1_digest(data: &[u8]) -> [u8; 20] {
    let mut msg = data.to_vec();
    let bit_len = (data.len() as u64) * 8;
    msg.push(0x80);
    while (msg.len() % 64) != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    let mut h0: u32 = 0x6745_2301;
    let mut h1: u32 = 0xefcd_ab89;
    let mut h2: u32 = 0x98ba_dcfe;
    let mut h3: u32 = 0x1032_5476;
    let mut h4: u32 = 0xc3d2_e1f0;

    for chunk in msg.chunks_exact(64) {
        let mut w = [0u32; 80];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let (mut a, mut b, mut c, mut d, mut e) = (h0, h1, h2, h3, h4);
        for i in 0..80 {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5a82_7999),
                20..=39 => (b ^ c ^ d, 0x6ed9_eba1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8f1b_bcdc),
                _ => (b ^ c ^ d, 0xca62_c1d6),
            };
            let temp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(w[i]);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = temp;
        }
        h0 = h0.wrapping_add(a);
        h1 = h1.wrapping_add(b);
        h2 = h2.wrapping_add(c);
        h3 = h3.wrapping_add(d);
        h4 = h4.wrapping_add(e);
    }
    let mut out = [0u8; 20];
    out[0..4].copy_from_slice(&h0.to_be_bytes());
    out[4..8].copy_from_slice(&h1.to_be_bytes());
    out[8..12].copy_from_slice(&h2.to_be_bytes());
    out[12..16].copy_from_slice(&h3.to_be_bytes());
    out[16..20].copy_from_slice(&h4.to_be_bytes());
    out
}

fn hmac_sha1(key: &[u8], data: &[u8]) -> [u8; 20] {
    let mut k_block = [0u8; 64];
    if key.len() > 64 {
        let h = sha1_digest(key);
        k_block[..20].copy_from_slice(&h);
    } else {
        k_block[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5cu8; 64];
    for i in 0..64 {
        ipad[i] ^= k_block[i];
        opad[i] ^= k_block[i];
    }
    let mut inner = Vec::with_capacity(64 + data.len());
    inner.extend_from_slice(&ipad);
    inner.extend_from_slice(data);
    let ih = sha1_digest(&inner);

    let mut outer = Vec::with_capacity(64 + 20);
    outer.extend_from_slice(&opad);
    outer.extend_from_slice(&ih);
    zeroize(&mut k_block);
    sha1_digest(&outer)
}

fn decode_base32(secret: &str) -> Option<Vec<u8>> {
    let clean: String = secret
        .trim()
        .chars()
        .filter(|c| !c.is_whitespace() && *c != '-' && *c != '=')
        .map(|c| c.to_ascii_uppercase())
        .collect();
    if clean.is_empty() {
        return None;
    }
    let mut out = Vec::with_capacity((clean.len() * 5) / 8);
    let mut buf = 0u32;
    let mut bits = 0u32;
    for ch in clean.chars() {
        let val = match ch {
            'A'..='Z' => (ch as u32) - ('A' as u32),
            '2'..='7' => ((ch as u32) - ('2' as u32)) + 26,
            _ => return None,
        };
        buf = (buf << 5) | val;
        bits += 5;
        if bits >= 8 {
            bits -= 8;
            out.push(((buf >> bits) & 0xff) as u8);
        }
    }
    Some(out)
}

/// Generate a 6-digit RFC 6238 TOTP code and seconds remaining in the 30-second window.
pub fn generate_totp(base32_secret: &str, unix_secs: u64) -> Option<(String, u64)> {
    let key = decode_base32(base32_secret)?;
    if key.is_empty() {
        return None;
    }
    let counter = unix_secs / 30;
    let rem = 30 - (unix_secs % 30);
    let digest = hmac_sha1(&key, &counter.to_be_bytes());
    let offset = (digest[19] & 0x0f) as usize;
    let bin = (((digest[offset] & 0x7f) as u32) << 24)
        | ((digest[offset + 1] as u32) << 16)
        | ((digest[offset + 2] as u32) << 8)
        | (digest[offset + 3] as u32);
    let code = format!("{:06}", bin % 1_000_000);
    Some((code, rem))
}

/// Generate a random password from CSPRNG (`getrandom`) with guaranteed character-class variety.
pub fn generate_password(
    len: usize,
    upper: bool,
    lower: bool,
    digits: bool,
    symbols: bool,
) -> String {
    let len = len.clamp(6, 64);
    let mut pools: Vec<&[u8]> = Vec::new();
    if upper {
        pools.push(b"ABCDEFGHJKLMNPQRSTUVWXYZ");
    }
    if lower {
        pools.push(b"abcdefghijkmnopqrstuvwxyz");
    }
    if digits {
        pools.push(b"23456789");
    }
    if symbols {
        pools.push(b"!@#$%^&*()-_=+[]{}?");
    }
    if pools.is_empty() {
        pools.push(b"abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789");
    }
    let combined: Vec<u8> = pools.iter().flat_map(|p| p.iter().copied()).collect();
    let mut rnd = vec![0u8; len * 2];
    let _ = getrandom(&mut rnd);

    let mut chars: Vec<u8> = Vec::with_capacity(len);
    for (i, pool) in pools.iter().enumerate() {
        if chars.len() < len {
            chars.push(pool[(rnd[i] as usize) % pool.len()]);
        }
    }
    let mut idx = pools.len();
    while chars.len() < len {
        let r = rnd.get(idx).copied().unwrap_or(42) as usize;
        chars.push(combined[r % combined.len()]);
        idx += 1;
    }
    // Fisher-Yates shuffle using remaining CSPRNG bytes
    for i in (1..chars.len()).rev() {
        let r = rnd.get(len + i).copied().unwrap_or(i as u8) as usize;
        let j = r % (i + 1);
        chars.swap(i, j);
    }
    String::from_utf8(chars).unwrap_or_else(|_| "PinePass#2026".to_string())
}

pub fn password_strength(pw: &str) -> (&'static str, f64) {
    if pw.is_empty() {
        return ("Empty", 0.0);
    }
    let mut classes = 0u32;
    if pw.chars().any(|c| c.is_ascii_lowercase()) {
        classes += 1;
    }
    if pw.chars().any(|c| c.is_ascii_uppercase()) {
        classes += 1;
    }
    if pw.chars().any(|c| c.is_ascii_digit()) {
        classes += 1;
    }
    if pw.chars().any(|c| !c.is_ascii_alphanumeric()) {
        classes += 1;
    }
    let score = ((pw.len() as f64 / 20.0).min(0.6) + (classes as f64 * 0.1)).min(1.0);
    let label = if pw.len() < 8 || classes < 2 {
        "Weak"
    } else if pw.len() < 12 || classes < 3 {
        "Fair"
    } else if pw.len() < 16 {
        "Strong"
    } else {
        "Very Strong"
    };
    (label, score)
}

pub fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(((input.len() + 2) / 3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((n >> 18) & 63) as usize] as char);
        out.push(TABLE[((n >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 {
            TABLE[((n >> 6) & 63) as usize] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            TABLE[(n & 63) as usize] as char
        } else {
            '='
        });
    }
    out
}

pub fn base64_decode(input: &str) -> Option<Vec<u8>> {
    let val = |c: u8| -> Option<u32> {
        match c {
            b'A'..=b'Z' => Some((c - b'A') as u32),
            b'a'..=b'z' => Some((c - b'a' + 26) as u32),
            b'0'..=b'9' => Some((c - b'0' + 52) as u32),
            b'+' => Some(62),
            b'/' => Some(63),
            _ => None,
        }
    };
    let bytes: Vec<u8> = input
        .bytes()
        .filter(|b| !b.is_ascii_whitespace())
        .collect();
    if bytes.is_empty() || (bytes.len() % 4) != 0 {
        return None;
    }
    let mut out = Vec::with_capacity((bytes.len() / 4) * 3);
    for chunk in bytes.chunks_exact(4) {
        let a = val(chunk[0])?;
        let b = val(chunk[1])?;
        let c_pad = chunk[2] == b'=';
        let d_pad = chunk[3] == b'=';
        let c = if c_pad { 0 } else { val(chunk[2])? };
        let d = if d_pad { 0 } else { val(chunk[3])? };
        let n = (a << 18) | (b << 12) | (c << 6) | d;
        out.push(((n >> 16) & 0xff) as u8);
        if !c_pad {
            out.push(((n >> 8) & 0xff) as u8);
        }
        if !d_pad {
            out.push((n & 0xff) as u8);
        }
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rfc8439_section_2_8_2_aead_vector_matches_exact() {
        let key: [u8; 32] = [
            0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89, 0x8a, 0x8b, 0x8c, 0x8d,
            0x8e, 0x8f, 0x90, 0x91, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0x9b,
            0x9c, 0x9d, 0x9e, 0x9f,
        ];
        let nonce: [u8; 12] = [
            0x07, 0x00, 0x00, 0x00, 0x40, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47,
        ];
        let aad: [u8; 12] = [
            0x50, 0x51, 0x52, 0x53, 0xc0, 0xc1, 0xc2, 0xc3, 0xc4, 0xc5, 0xc6, 0xc7,
        ];
        let pt = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.";
        let expected_ct: [u8; 114] = [
            0xd3, 0x1a, 0x8d, 0x34, 0x64, 0x8e, 0x60, 0xdb, 0x7b, 0x86, 0xaf, 0xbc, 0x53, 0xef,
            0x7e, 0xc2, 0xa4, 0xad, 0xed, 0x51, 0x29, 0x6e, 0x08, 0xfe, 0xa9, 0xe2, 0xb5, 0xa7,
            0x36, 0xee, 0x62, 0xd6, 0x3d, 0xbe, 0xa4, 0x5e, 0x8c, 0xa9, 0x67, 0x12, 0x82, 0xfa,
            0xfb, 0x69, 0xda, 0x92, 0x72, 0x8b, 0x1a, 0x71, 0xde, 0x0a, 0x9e, 0x06, 0x0b, 0x29,
            0x05, 0xd6, 0xa5, 0xb6, 0x7e, 0xcd, 0x3b, 0x36, 0x92, 0xdd, 0xbd, 0x7f, 0x2d, 0x77,
            0x8b, 0x8c, 0x98, 0x03, 0xae, 0xe3, 0x28, 0x09, 0x1b, 0x58, 0xfa, 0xb3, 0x24, 0xe4,
            0xfa, 0xd6, 0x75, 0x94, 0x55, 0x85, 0x80, 0x8b, 0x48, 0x31, 0xd7, 0xbc, 0x3f, 0xf4,
            0xde, 0xf0, 0x8e, 0x4b, 0x7a, 0x9d, 0xe5, 0x76, 0xd2, 0x65, 0x86, 0xce, 0xc6, 0x4b,
            0x61, 0x16,
        ];
        let expected_tag: [u8; 16] = [
            0x1a, 0xe1, 0x0b, 0x59, 0x4f, 0x09, 0xe2, 0x6a, 0x7e, 0x90, 0x2e, 0xcb, 0xd0, 0x60,
            0x06, 0x91,
        ];

        let (ct, tag) = encrypt_aead(&key, &nonce, &aad, pt);
        assert_eq!(ct.as_slice(), &expected_ct);
        assert_eq!(tag, expected_tag);
        let dec = decrypt_aead(&key, &nonce, &aad, &ct, &tag).expect("decrypt");
        assert_eq!(dec.as_slice(), pt);
    }

    #[test]
    fn vault_encryption_rejects_wrong_password_tampering_and_cross_domain() {
        let secret = br#"{"entries":["top-secret"]}"#;
        let blob = encrypt_vault("CorrectHorse99!", b"blackbook", secret).expect("encrypt");
        let ok = decrypt_vault("CorrectHorse99!", b"blackbook", &blob).expect("decrypt");
        assert_eq!(ok, secret);
        assert!(decrypt_vault("WrongPassword!", b"blackbook", &blob).is_err());
        assert!(decrypt_vault("CorrectHorse99!", b"passwords", &blob).is_err());

        let mut tampered = blob.clone();
        tampered[40] ^= 0xff;
        assert!(decrypt_vault("CorrectHorse99!", b"blackbook", &tampered).is_err());
    }

    #[test]
    fn rfc6238_totp_and_password_generator_work() {
        // RFC 6238 test secret ("12345678901234567890" in Base32), t=59 -> 94287082 mod 10^6 = 287082
        let (code, rem) =
            generate_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59).expect("valid totp");
        assert_eq!(code, "287082");
        assert_eq!(rem, 1);

        let pw = generate_password(18, true, true, true, true);
        assert_eq!(pw.len(), 18);
        assert!(pw.chars().any(|c| c.is_ascii_uppercase()));
        assert!(pw.chars().any(|c| c.is_ascii_lowercase()));
        assert!(pw.chars().any(|c| c.is_ascii_digit()));
    }

    #[test]
    fn base64_roundtrip_works() {
        let data = b"\x00\x01\x02PineContactsVault\xff";
        let enc = base64_encode(data);
        let dec = base64_decode(&enc).expect("decode");
        assert_eq!(dec.as_slice(), data);
    }
}
