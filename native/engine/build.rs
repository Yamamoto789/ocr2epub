fn main() {
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        println!("cargo:rerun-if-changed=src/vision.m");
        cc::Build::new()
            .file("src/vision.m")
            .flag("-fobjc-arc")
            .compile("vision_bridge");
        for framework in ["Vision", "Foundation", "CoreGraphics"] {
            println!("cargo:rustc-link-lib=framework={framework}");
        }
    }
}
