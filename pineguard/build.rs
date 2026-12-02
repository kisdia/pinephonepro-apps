use std::env;
use std::path::PathBuf;
use std::process::Command;

fn pkg_config(args: &[&str]) -> Vec<String> {
    let out = Command::new("pkg-config")
        .args(args)
        .output()
        .expect("Failed to execute pkg-config");
    assert!(
        out.status.success(),
        "pkg-config {:?} failed: {}",
        args,
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout)
        .expect("Invalid UTF-8 from pkg-config")
        .split_whitespace()
        .map(String::from)
        .collect()
}

fn main() {
    println!("cargo:rerun-if-changed=src/gst_shim.c");
    println!("cargo:rerun-if-changed=build.rs");

    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR not set"));
    let obj_path = out_dir.join("gst_shim.o");
    let lib_path = out_dir.join("libgst_shim.a");

    let cflags = pkg_config(&["--cflags", "gstreamer-1.0", "gstreamer-app-1.0", "gstreamer-video-1.0"]);
    let libs = pkg_config(&["--libs", "gstreamer-1.0", "gstreamer-app-1.0", "gstreamer-video-1.0"]);

    let cc = env::var("CC").unwrap_or_else(|_| "cc".to_string());
    let status = Command::new(&cc)
        .args(["-O2", "-fPIC", "-Wall", "-Wextra", "-c", "src/gst_shim.c", "-o"])
        .arg(&obj_path)
        .args(&cflags)
        .status()
        .expect("Failed to run C compiler");
    assert!(status.success(), "C compiler failed on src/gst_shim.c");

    let ar = env::var("AR").unwrap_or_else(|_| "ar".to_string());
    let ar_status = Command::new(&ar)
        .arg("rcs")
        .arg(&lib_path)
        .arg(&obj_path)
        .status()
        .expect("Failed to invoke ar");
    assert!(ar_status.success(), "ar failed archiving libgst_shim.a");

    println!("cargo:rustc-link-search=native={}", out_dir.display());
    println!("cargo:rustc-link-lib=static=gst_shim");

    for flag in libs {
        if let Some(dir) = flag.strip_prefix("-L") {
            println!("cargo:rustc-link-search=native={dir}");
        } else if let Some(lib) = flag.strip_prefix("-l") {
            println!("cargo:rustc-link-lib={lib}");
        }
    }
}
