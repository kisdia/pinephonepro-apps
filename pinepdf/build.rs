use std::env;
use std::path::PathBuf;
use std::process::Command;

fn pkg_config(args: &[&str]) -> Vec<String> {
    let out = Command::new("pkg-config")
        .args(args)
        .output()
        .expect("Failed to execute pkg-config; ensure pkg-config is installed");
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
    println!("cargo:rerun-if-changed=src/poppler_shim.c");
    println!("cargo:rerun-if-changed=build.rs");

    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR not set"));
    let obj_path = out_dir.join("poppler_shim.o");
    let lib_path = out_dir.join("libpoppler_shim.a");

    let cflags = pkg_config(&["--cflags", "poppler-glib", "cairo-pdf"]);
    let libs = pkg_config(&["--libs", "poppler-glib", "cairo-pdf"]);

    let cc = env::var("CC").unwrap_or_else(|_| "cc".to_string());
    let mut compile = Command::new(&cc);
    compile
        .args(["-O2", "-fPIC", "-Wall", "-Wextra", "-c", "src/poppler_shim.c", "-o"])
        .arg(&obj_path)
        .args(&cflags);
    let status = compile.status().expect("Failed to invoke C compiler");
    assert!(status.success(), "C compiler failed on src/poppler_shim.c");

    let ar = env::var("AR").unwrap_or_else(|_| "ar".to_string());
    let ar_status = Command::new(&ar)
        .arg("rcs")
        .arg(&lib_path)
        .arg(&obj_path)
        .status()
        .expect("Failed to invoke ar");
    assert!(ar_status.success(), "ar failed creating libpoppler_shim.a");

    println!("cargo:rustc-link-search=native={}", out_dir.display());
    println!("cargo:rustc-link-lib=static=poppler_shim");

    for flag in libs {
        if let Some(dir) = flag.strip_prefix("-L") {
            println!("cargo:rustc-link-search=native={dir}");
        } else if let Some(lib) = flag.strip_prefix("-l") {
            println!("cargo:rustc-link-lib={lib}");
        }
    }
}
