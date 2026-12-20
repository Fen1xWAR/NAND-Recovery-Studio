# Native USB reader (experimental, GPL-3.0-or-later)

This separate executable links the open source [minipro-core 0.16.0](https://crates.io/crates/minipro-core/0.16.0) library ([upstream source](https://github.com/Arcturus808/minipro-rs/tree/v0.16.0), GPL-3.0-or-later). It exposes only programmer information, offline NAND search and experimental T76 read-only physical block acquisition. It does not expose a write, erase, firmware-update or voltage override command.

Build from the repository root with Rust/Cargo:

    cargo test --manifest-path native-reader/Cargo.toml
    cargo build --release --manifest-path native-reader/Cargo.toml --locked

Copy the generated executable into `bin/` (or use it in the native-reader/target/release directory). The CI package includes this source and the generated dependency lockfile.

The library uses native USB (nusb; WinUSB on Windows). Install the appropriate trusted OS driver/permissions separately. T76 requires a local compatible algorithm.xml from the official XGecu software; do not download or use unknown FPGA algorithms. See HARDWARE.md. The program does not provision firmware, download algorithms, or update your programmer.

The T76 read path is experimental. Upstream T76 SPI-NAND reports hardware testing on GD5F1GQ5UExxG; parallel NAND, multi-die/LUN and recent SSD TLC/QLC are not established by that result. T48 and T56 have model/firmware probing and offline NAND catalog search; raw NAND protocol remains unavailable here. The GUI can import verified-size Xgpro RAW files. Test with disposable media first.

Protocol (local stdout only): each structured result begins `NRS_JSON `, followed by one JSON object. The Python parent creates a private work directory and a cancellation marker on request. Output creation is exclusive, and the worker ends transactions after ordinary read errors and cancellation. USB timeouts or abrupt process death can require unplugging the programmer to remove power.
