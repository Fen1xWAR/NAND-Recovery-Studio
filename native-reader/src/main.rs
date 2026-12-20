//! Read-only native USB worker. No programming, erase, firmware update or
//! automatic voltage overrides are exposed by this executable.
use minipro_core::{
    device::{ChipType, DataOrg, Device, ProgrammerModel, MP_ICSP_ONLY},
    operations::{check_ovc, normalize_chip_id},
    protocol::DataSet,
    DatabasePaths, MiniproHandle, find_device, list_devices_for_model,
};
use serde_json::{json, Value};
use std::{env, fs::OpenOptions, io::{self, Write}, path::Path, sync::Arc};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const ABI: u64 = 2;
mod spi_nand;

fn emit(value: Value) -> Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "NRS_JSON {}", value)?;
    out.flush()?;
    Ok(())
}

#[derive(Clone, Copy, Debug)]
struct Geometry { page: u32, spare: u32, ppb: u32, blocks: u32, bytes: u64 }
impl Geometry {
    fn from_device(d: &Device, strict: bool) -> Result<Self> {
        if d.chip_type != ChipType::Nand as u32 || d.protocol_id != 0x2d
            || d.flags.custom_protocol || d.flags.prog_support == MP_ICSP_ONLY
            || d.flags.data_org != DataOrg::Bytes || d.chip_id == 0
            || d.chip_id == u32::MAX {
            return Err("Not a supported x8 NAND with a known chip ID".into());
        }
        let stride = u32::from(d.write_buffer_size);
        if stride == 0 { return Err("Missing NAND page geometry".into()); }
        // XGecu stores page + spare bytes in the transfer-size field.
        let page = 1u32 << (31 - stride.leading_zeros());
        let spare = stride - page;
        let ppb = d.pages_per_block;
        if !(512..=32768).contains(&page) || spare == 0 || spare > 8192
            || ppb == 0 || ppb > 1024 || d.page_size == 0 || d.page_size > 65535 {
            return Err("Unsupported raw page/block geometry".into());
        }
        let block = u64::from(stride) * u64::from(ppb);
        let bytes = u64::from(d.code_memory_size);
        // Upstream T76 uses 32-bit byte addresses and 16-bit block indices.
        // Require the vendor block count to match the total, including the
        // packed SPI-NAND case; a wrapped u32 database size must not pass.
        // Never allow a partial block or a wrapping address.
        if bytes == 0 || bytes % block != 0 || bytes / block > 65535
            || (strict && u64::from(d.page_size) != bytes / block)
            || block > 32 * 1024 * 1024 {
            return Err("Unsupported NAND capacity or erase-block geometry".into());
        }
        Ok(Self {page, spare, ppb, blocks: (bytes / block) as u32, bytes})
    }
    fn block_bytes(self) -> usize { ((self.page + self.spare) * self.ppb) as usize }
    fn json(self, d: &Device) -> Value {
        json!({"chip":d.name,"page_size":self.page,"spare_size":self.spare,
            "pages_per_block":self.ppb,"blocks":self.blocks,"bytes":self.bytes,
            "chip_id":format!("{:#010x}",d.chip_id)})
    }
}
fn db(alg: Option<&Path>) -> Result<DatabasePaths> {
    Ok(DatabasePaths::resolve(None, None, alg)?)
}
fn model(s: &str) -> Result<ProgrammerModel> {
    match s {
        "T48" => Ok(ProgrammerModel::T48),
        "T56" => Ok(ProgrammerModel::T56),
        "T76" => Ok(ProgrammerModel::T76),
        _ => Err("Unsupported programmer model".into()),
    }
}
fn read_raw(args: &[String]) -> Result<()> {
    // All values came from a fixed command schema, never an arbitrary command.
    let [chosen, chip, algorithm, output, cancel, expected_page, expected_spare, expected_bytes] = args else {
        return Err("Invalid read arguments".into());
    };
    if model(chosen)? == ProgrammerModel::T48 { return spi_nand::read(args,false); }
    if model(chosen)? != ProgrammerModel::T76 {
        return Err("T56 raw NAND is not implemented".into());
    }
    let alg = Path::new(algorithm);
    if !alg.is_file() { return Err("Local algorithm.xml is required".into()); }
    let paths = db(Some(alg))?;
    let device = find_device(&paths, chip, ProgrammerModel::T76)?;
    if device.name != *chip { return Err("Select the exact database name/package".into()); }
    let g = Geometry::from_device(&device, true)?;
    if g.page != expected_page.parse::<u32>()? || g.spare != expected_spare.parse::<u32>()?
        || g.bytes != expected_bytes.parse::<u64>()? {
        return Err("Chip geometry changed since selection".into());
    }
    let stop = Path::new(cancel);
    if stop.exists() { return Err("Cancelled before power-on".into()); }
    let mut f = OpenOptions::new().write(true).create_new(true).open(output)?;
    let mut h = MiniproHandle::open()?;
    if h.info.model != ProgrammerModel::T76 { return Err("Connected programmer is not T76".into()); }
    let firmware = h.info.firmware_str.clone();
    h.db_paths = Some(paths);
    let begun = h.begin_transaction(Arc::new(device));
    // Try END_TRANS even if setup was interrupted by an error after power-on.
    let result: Result<String> = (|| {
        begun?;
        let d = h.device()?.clone();
        let (_, actual) = h.protocol.get_chip_id(&h.usb, &d)?;
        if actual == 0 || actual == u32::MAX || normalize_chip_id(actual) != normalize_chip_id(d.chip_id) {
            return Err(format!("Chip ID mismatch: expected {:#010x}; received {:#010x}",d.chip_id,actual).into());
        }
        let chip_id = format!("{:#010x}",actual);
        emit(json!({"event":"progress","done":0,"total":g.bytes,"message":"Chip ID matched"}))?;
        let block = g.block_bytes();
        for index in 0..g.blocks {
            if stop.exists() { return Err("Cancelled".into()); }
            let address = u32::try_from(u64::from(index) * block as u64)?;
            let mut ds = DataSet {
                data: vec![0; block], address, block_count: (block / 64) as u32,
                page_type: 0, init: index == 0, total_blocks: g.blocks,
            };
            // One whole physical erase-block, including spare bytes.
            // No bad-block skipping, data correction, rewriting or reordering here.
            h.protocol.read_block(&h.usb, &d, &mut ds)?;
            if ds.data.len() != block { return Err("Short USB block".into()); }
            f.write_all(&ds.data)?;
            emit(json!({"event":"progress","done":u64::from(index+1)*block as u64,
                "total":g.bytes,"message":"Reading physical NAND"}))?;
        }
        if stop.exists() { return Err("Cancelled".into()); }
        check_ovc(&mut h)?;
        f.sync_all()?;
        Ok(chip_id)
    })();
    let ended = h.end_transaction();
    let chip_id = result?;
    ended?;
    emit(json!({"event":"complete","bytes":g.bytes,"chip":chip,"chip_id":chip_id,
        "firmware":firmware,"model":"T76","page_size":g.page,"spare_size":g.spare,
        "pages_per_block":g.ppb,"blocks":g.blocks,"layout":"physical-page+spare"}))
}

fn run() -> Result<()> {
    let args: Vec<String> = env::args().skip(1).collect();
    match args.as_slice() {
        [cmd] if cmd == "version" => emit(json!({"event":"version","abi":ABI,"driver":"minipro-core 0.16.0","version":env!("CARGO_PKG_VERSION")})),
        [cmd] if cmd == "probe" => {
            let h = MiniproHandle::open()?;
            emit(json!({"event":"probe","model":h.info.model.to_string(),
                "firmware":h.info.firmware_str,"raw_nand_candidate":matches!(h.info.model,ProgrammerModel::T48|ProgrammerModel::T76)}))
        }
        [cmd, selected, filter] if cmd == "search" => {
            let m = model(selected)?;
            if filter.len() < 3 || filter.len() > 100 { return Err("Enter 3-100 characters of the chip marking".into()); }
            if m==ProgrammerModel::T48 && spi_nand::CHIP.to_ascii_uppercase().contains(&filter.to_ascii_uppercase()) {
                return emit(json!({"event":"catalog","chips":[spi_nand::profile()]}));
            }
            let paths = db(None)?;
            let names = list_devices_for_model(&paths, Some(filter), m)?;
            let mut found = Vec::new();
            for entry in names.into_iter().take(500) {
                if let Ok(d) = find_device(&paths, &entry.name, m) {
                    if let Ok(g) = Geometry::from_device(&d, m==ProgrammerModel::T76) {
                        found.push(g.json(&d));
                        if found.len() >= 100 { break; }
                    }
                }
            }
            emit(json!({"event":"catalog","chips":found}))
        }
        [cmd, rest @ ..] if cmd == "read" => read_raw(rest),
        [cmd, rest @ ..] if cmd == "sample" => spi_nand::read(rest,true),
        _ => Err("Allowed commands: version, probe, search, sample, read".into()),
    }
}
fn main() {
    // Safety-related upstream environment overrides are not accepted.
    for (key, _) in env::vars_os() {
        let k = key.to_string_lossy().to_ascii_uppercase();
        if k.starts_with("T76_") || k.starts_with("MINIPRO_") {
            env::remove_var(key);
        }
    }
    if let Err(e) = run() {
        let _ = emit(json!({"event":"error","message":e.to_string()}));
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn device() -> Device {
        let mut d=Device::default();
        d.chip_type=ChipType::Nand as u32; d.protocol_id=0x2d;
        d.chip_id=0xc851; d.write_buffer_size=2176; d.page_size=1024;
        d.pages_per_block=64; d.code_memory_size=2176*64*1024;
        d
    }
    #[test] fn geometry_includes_spare() {
        let g=Geometry::from_device(&device(), true).unwrap();
        assert_eq!((g.page,g.spare,g.ppb,g.blocks),(2048,128,64,1024));
    }
    #[test] fn rejects_partial_block_and_wrong_type() {
        let mut d=device(); d.code_memory_size-=1;
        assert!(Geometry::from_device(&d, true).is_err());
        let mut d=device(); d.protocol_id=3;
        assert!(Geometry::from_device(&d, true).is_err());
    }
}
