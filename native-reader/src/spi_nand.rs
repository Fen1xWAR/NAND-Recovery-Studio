//! Experimental T48 software SPI. Winbond W25N01GV Rev Q, sections 3, 7, 8.
//! No NAND program, erase, write-enable, OTP, LUT modification or arbitrary
//! pin/voltage commands are reachable from the worker CLI.
use super::{emit, Result};
use minipro_core::{device::{Device, ProgrammerModel}, protocol::PinDriver, MiniproHandle};
use serde_json::{json, Value};
use std::{fs::OpenOptions, io::Write, path::Path, thread, time::{Duration, Instant}};

pub const CHIP: &str = "W25N01GVZEIG@WSON8-T48";
pub const PAGE: usize = 2048;
pub const SPARE: usize = 64;
pub const STRIDE: usize = PAGE + SPARE;
pub const PAGES: u32 = 65536;
pub const BYTES: u64 = STRIDE as u64 * PAGES as u64;
const ID: [u8; 3] = [0xef, 0xaa, 0x21];
const ID_STR: &str = "0x00efaa21";
pub fn profile() -> Value {
    json!({"chip":CHIP,"chip_id":ID_STR,"page_size":PAGE,"spare_size":SPARE,
           "pages_per_block":64,"blocks":1024,"bytes":BYTES})
}

// Fixed command shapes, checked again at the actual transport boundary.
fn allowed(tx: &[u8], length: usize) -> bool {
    match tx {
        [0x9f, 0] => length == 3,
        [0x0f, 0xa0 | 0xb0 | 0xc0] => length == 1,
        [0xa5, 0] => length == 80,
        [0x1f, 0xb0, 0x08 | 0x18] => length == 0,
        [0x13, 0, _, _] => length == 0,
        [0x03, 0, 0, 0] => length == STRIDE,
        _ => false,
    }
}
trait Bus {
    fn exchange(&mut self, command: &[u8], response: &mut [u8]) -> Result<()>;
    fn check(&self) -> Result<()>;
    fn page_done(&mut self, _n: u32) -> Result<()> { Ok(()) }
}
fn exchange(bus: &mut impl Bus, command: &[u8], response: &mut [u8]) -> Result<()> {
    if !allowed(command,response.len()) { return Err("Internal SPI command rejected".into()); }
    bus.exchange(command,response)
}
fn reg(bus: &mut impl Bus, address: u8) -> Result<u8> {
    let mut b=[0]; exchange(bus,&[0x0f,address],&mut b)?; Ok(b[0])
}
fn wait_ready(bus: &mut impl Bus) -> Result<()> {
    let start=Instant::now();
    loop {
        bus.check()?;
        let status=reg(bus,0xc0)?;
        if status & 2 != 0 { return Err("Unexpected write-enable latch".into()); }
        if status & 1 == 0 { return Ok(()); }
        if start.elapsed()>Duration::from_secs(5) { return Err("NAND BUSY timeout".into()); }
        thread::sleep(Duration::from_millis(1));
    }
}
fn identify(bus: &mut impl Bus) -> Result<u8> {
    let mut id=[0;3]; exchange(bus,&[0x9f,0],&mut id)?;
    if id != ID { return Err(format!("JEDEC ID mismatch: expected EF AA 21, received {:02X?}",id).into()); }
    wait_ready(bus)?;
    // Reject remapped blocks, including retired LUT links: cannot promise
    // physical addressing when an internal remap has ever been recorded.
    let mut lut=[0;80]; exchange(bus,&[0xa5,0],&mut lut)?;
    if lut.iter().any(|&v|v!=0) { return Err("Non-empty internal BBM LUT; physical addressing cannot be guaranteed".into()); }
    // Require entire array protected on power-up; never change SR-1.
    if reg(bus,0xa0)? & 0x78 != 0x78 { return Err("NAND array is not fully write-protected; refusing acquisition".into()); }
    let config=reg(bus,0xb0)?;
    // Reject OTP access/lock, reserved bits and continuous-read mode.
    // Only the two exact configurations below may ever be sent.
    if !matches!(config,0x08|0x18) { return Err("Unexpected configuration; refusing to alter NAND status".into()); }
    Ok(config)
}
fn config_raw(bus:&mut impl Bus, value:u8)->Result<()> {
    exchange(bus,&[0x1f,0xb0,value],&mut [])?;
    wait_ready(bus)?;
    if reg(bus,0xb0)?!=value { return Err("Could not verify volatile ECC/BUF configuration; no RAW dump".into()); }
    Ok(())
}
fn page(bus: &mut impl Bus, row: u16, data:&mut [u8;STRIDE])->Result<()> {
    bus.check()?;
    let [hi,lo]=row.to_be_bytes();
    exchange(bus,&[0x13,0,hi,lo],&mut [])?;
    wait_ready(bus)?;
    exchange(bus,&[0x03,0,0,0],data)
}
fn acquire(bus:&mut impl Bus, count:u32, mut save:impl FnMut(u32,&[u8])->Result<()>)->Result<()> {
    if count==0 || count>PAGES { return Err("Invalid page count".into()); }
    let original=identify(bus)?;
    // Configuration is volatile; no WREN is sent, and OTP-related bits stay
    // zero. The T48 power reset is performed even when this closure fails.
    let result:Result<()>=(|| {
        if original!=0x08 { config_raw(bus,0x08)?; }
        let mut data=[0;STRIDE];
        for i in 0..count {
            page(bus,i as u16,&mut data)?;
            if i==0 {
                let mut verification=[0;STRIDE];
                page(bus,0,&mut verification)?;
                if verification!=data { return Err("First-page repeat mismatch; acquisition aborted".into()); }
            }
            bus.page_done(i+1)?;
            save(i,&data)?;
        }
        Ok(())
    })();
    // Restore on success. On error/cancel the caller resets power instead;
    // no further SPI traffic on a possibly disconnected or stalled bus.
    result?;
    if original!=0x08 { config_raw(bus,original)?; }
    Ok(())
}

// DIP-8 top-aligned socket mapping: left pins 1..4 and right 37..40.
// Pin indexes are zero-based, matching minipro-core's 40-pin arrays.
const CS:usize=0; const MISO:usize=1; const WP:usize=2; const GND:usize=3;
const MOSI:usize=36; const CLK:usize=37; const HOLD:usize=38; const VCC:usize=39;
struct T48Bus<'a> {
    h:&'a MiniproHandle,
    stop:&'a Path,
    state:[u8;40],
    total:u64,
    completed:u64,
    last_heartbeat:Instant,
}
impl<'a> T48Bus<'a> {
    fn setup(&mut self)->Result<()> {
        self.check()?;
        let p=&self.h.protocol; let usb=&self.h.usb;
        p.reset_state(usb)?;
        // DAC index 2 -> native 0x10 (3.0 V); NOT the database's 3 V
        // index nor its custom-protocol native DAC code. Route no VPP.
        // Set the rail before connecting it to the socket.
        p.set_voltages(usb,2,0)?;
        let mut rails=[PinDriver::default();40];
        rails[GND].gnd=true; rails[VCC].vcc=true;
        p.set_pin_drivers(usb,&rails)?;
        p.set_voltages(usb,2,0)?;
        // Adapter must provide passive /CS and /HOLD pull-ups to VCC.
        // All unselected pins remain inputs; never drive DO, VCC or GND.
        let mut directions=[1;40];
        for pin in [CS,WP,MOSI,CLK,HOLD] { directions[pin]=0; }
        p.set_zif_direction(usb,&directions)?;
        self.state[CS]=1; self.state[HOLD]=1; // WP stays low.
        p.set_zif_state(usb,&self.state)?;
        thread::sleep(Duration::from_millis(20));
        self.ovc()
    }
    fn ovc(&self)->Result<()> {
        let (_,status)=self.h.protocol.get_ovc_status(&self.h.usb,&Device::default())?;
        if status!=0 { return Err("T48 reported overcurrent; power will be reset".into()); }
        Ok(())
    }
    fn pin(&mut self,index:usize,value:u8)->Result<()> {
        self.state[index]=value;
        self.h.protocol.set_zif_state(&self.h.usb,&self.state)?;
        Ok(())
    }
    fn byte(&mut self,out:u8,read:bool)->Result<u8> {
        let mut val=0;
        for i in (0..8).rev() {
            if !read { self.pin(MOSI,(out>>i)&1)?; }
            self.pin(CLK,1)?;
            if read {
                let pins=self.h.protocol.get_zif_state(&self.h.usb)?;
                val=(val<<1)|(pins.get(MISO).copied().ok_or("Short GPIO response")?&1);
            }
            self.pin(CLK,0)?;
        }
        Ok(val)
    }
}
impl Bus for T48Bus<'_> {
    fn page_done(&mut self,n:u32) -> Result<()> { self.ovc()?; self.completed=n as u64*STRIDE as u64; Ok(()) }
    fn check(&self)->Result<()> {
        if self.stop.exists() { return Err("Cancelled".into()); }
        Ok(())
    }
    fn exchange(&mut self,command:&[u8],response:&mut [u8])->Result<()> {
        self.check()?;
        if !allowed(command,response.len()) { return Err("Unsafe SPI transaction".into()); }
        self.pin(CS,0)?;
        let result:Result<()>=(||{
            for &b in command { self.byte(b,false)?; }
            self.pin(MOSI,0)?;
            for (i,b) in response.iter_mut().enumerate() {
                if i%16==0 {
                    self.check()?;
                    if self.last_heartbeat.elapsed()>Duration::from_secs(5) {
                        emit(json!({"event":"progress","done":self.completed,"total":self.total,
                            "message":"T48 GPIO SPI — reading / verifying page"}))?;
                        self.last_heartbeat=Instant::now();
                    }
                }
                *b=self.byte(0,true)?;
            }
            Ok(())
        })();
        // Always release CS before exiting an exchange, even on cancel.
        let release=self.pin(CS,1);
        result?; release?;
        Ok(())
    }
}

pub fn read(args:&[String],sample:bool)->Result<()> {
    let [chosen,chip,algorithm,output,cancel,expected_page,expected_spare,expected_bytes]=args else {
        return Err("Invalid T48 read arguments".into());
    };
    if chosen!="T48" || chip!=CHIP || algorithm!="-" ||
       expected_page.parse::<usize>()?!=PAGE || expected_spare.parse::<usize>()?!=SPARE ||
       expected_bytes.parse::<u64>()?!=BYTES {
        return Err("Only the fixed W25N01GVZEIG@WSON8-T48 profile is supported without Xgpro".into());
    }
    let stop=Path::new(cancel);
    if stop.exists() { return Err("Cancelled before power-on".into()); }
    let h=MiniproHandle::open()?;
    if h.info.model!=ProgrammerModel::T48 { return Err("Connected programmer is not T48".into()); }
    let firmware=h.info.firmware_str.clone();
    let mut f=OpenOptions::new().write(true).create_new(true).open(output)?;
    let count=if sample {1}else{PAGES};
    let total=count as u64*STRIDE as u64;
    let mut bus=T48Bus{h:&h,stop,state:[0;40],total,completed:0,last_heartbeat:Instant::now()};
    let result:Result<()>=(||{
        bus.setup()?;
        emit(json!({"event":"progress","done":0,"total":total,"message":"T48 SPI NAND — chip ID / configuration"}))?;
        // A separate callback borrows only the output file.
        acquire(&mut bus,count,|i,data|{
            f.write_all(data)?;
            emit(json!({"event":"progress","done":(i as u64+1)*STRIDE as u64,"total":total,
                         "message":"T48 SPI NAND — physical page + OOB"}))
        })?;
        bus.check()?; bus.ovc()?; f.sync_all()?;
        Ok(())
    })();
    let reset=h.protocol.reset_state(&h.usb);
    if let Err(e)=reset { return Err(format!("T48 power reset failed; DISCONNECT USB: {e}").into()); }
    result?;
    emit(json!({"event":"complete","bytes":total,"chip":CHIP,"chip_id":ID_STR,
          "model":"T48","firmware":firmware,"page_size":PAGE,"spare_size":SPARE,
          "pages_per_block":64,"blocks":1024,"layout":"physical-page+spare",
          "backend":"t48-spi-bitbang","complete_chip":!sample,"verified_first_page":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[derive(Default)]
    struct Fake { commands:Vec<Vec<u8>>,id_bad:bool,lut_bad:bool,config:u8,row:u16,reads:u32,mismatch:bool }
    impl Bus for Fake {
        fn check(&self)->Result<()> { Ok(()) }
        fn exchange(&mut self,c:&[u8],r:&mut [u8])->Result<()> {
            assert!(allowed(c,r.len())); self.commands.push(c.to_vec());
            match c {
                [0x9f,0]=>r.copy_from_slice(if self.id_bad { &[0;3] } else { &ID }),
                [0xa5,0]=>{r.fill(0);if self.lut_bad {r[0]=0x80;}},
                [0x0f,0xa0]=>r[0]=0x7c,
                [0x0f,0xb0]=>r[0]=self.config,
                [0x0f,0xc0]=>r[0]=0,
                [0x1f,0xb0,v]=>self.config=*v,
                [0x13,0,hi,lo]=>self.row=u16::from_be_bytes([*hi,*lo]),
                [0x03,0,0,0]=>{self.reads+=1; r.fill(self.row as u8);r[STRIDE-1]=0x5a;
                    if self.mismatch && self.reads==2 {r[0]=1;}},
                _=>panic!("unexpected command")
            };
            Ok(())
        }
    }
    #[test] fn pages_include_oob_and_first_page_repeat() {
        let mut b=Fake{config:0x18,..Default::default()};
        let mut pages=Vec::new();acquire(&mut b,2,|_,d|{pages.push(d.to_vec());Ok(())}).unwrap();
        assert_eq!(b.config,0x18);assert_eq!(b.reads,3);
        assert_eq!(pages[0].len(),2112);assert_eq!(pages[1][0],1);assert_eq!(pages[0][2111],0x5a);
        assert!(b.commands.contains(&vec![0x13,0,0,1]));
    }
    #[test] fn wrong_id_and_lut_rejected_before_config_change() {
        for mut b in [Fake{id_bad:true,..Default::default()},Fake{lut_bad:true,..Default::default()}] {
            assert!(acquire(&mut b,1,|_,_|panic!("saved")).is_err());
            assert!(!b.commands.iter().any(|x|x[0]==0x1f));
        }
    }
    #[test] fn repeat_mismatch_prevents_save() {
        let mut b=Fake{config:0x18,mismatch:true,..Default::default()};
        assert!(acquire(&mut b,1,|_,_|panic!("saved")).is_err());
    }
    #[test] fn no_dangerous_commands() {
        for c in [&[0x06][..],&[0xd8,0,0,0],&[0x10,0,0,0],&[0x1f,0xa0,0],&[0x1f,0xb0,0xc8]] {
            assert!(!allowed(c,0));
        }
    }
}
