import asyncio,struct,json,hashlib,sys,uuid,base64
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad,unpad
from bleak import BleakClient,BleakScanner
TX="0000bbb0-0000-1000-8000-00805f9b34fb"; RX="0000bbb1-0000-1000-8000-00805f9b34fb"; IVB=b"0000000000000000"
k=lambda a:hashlib.md5(a.encode()).digest()
enc=lambda a,p:base64.b64encode(AES.new(k(a),AES.MODE_CBC,IVB).encrypt(pad(p.encode(),16))).decode()
def dec(a,s):
    try:return unpad(AES.new(k(a),AES.MODE_CBC,IVB).decrypt(base64.b64decode(s)),16).decode('utf-8','replace')
    except Exception as e:return f"<decfail {e}>"
fr=lambda c,d=b"":struct.pack('<HH',c,len(d))+d
async def writepkt(c,pkt,single,resp):
    if single:
        await c.write_gatt_char(TX,pkt,response=resp)
    else:
        for i in range(0,len(pkt),20):
            await c.write_gatt_char(TX,pkt[i:i+20],response=resp);await asyncio.sleep(0.03)
async def attempt(addr,mode):
    dev=await BleakScanner.find_device_by_address(addr,timeout=12.0)
    if not dev:return "no-adv"
    buf=bytearray()
    def cb(_,d):buf.extend(bytes(d))
    async with BleakClient(dev,timeout=20.0) as c:
        try:
            if hasattr(c,"_backend") and hasattr(c._backend,"_acquire_mtu"): await c._backend._acquire_mtu()
        except Exception:pass
        mtu=getattr(c,"mtu_size","?")
        await c.start_notify(RX,cb)
        buf.clear()
        await writepkt(c,fr(9),True,False); await asyncio.sleep(2.0)
        r=bytes(buf)
        if not r:return f"no-devinfo(mtu{mtu})"
        p=r[4:];dl=p[0];did=p[1:1+dl].decode();o=1+dl;al=p[o];ak=p[o+1:o+1+al].decode()
        au=str(uuid.uuid4());pt=json.dumps({"app_uuid":au,"device_uuid":""},separators=(',',':'))
        ac=enc(ak,pt); pkt=fr(0,ac.encode('ascii'))
        single,resp=mode
        print(f"  mtu={mtu} devinfo ok ({did}) -> cmd0 single={single} resp={resp} pktlen={len(pkt)}",flush=True)
        buf.clear()
        try:await writepkt(c,pkt,single,resp)
        except Exception as e:return f"write-fail({e.__class__.__name__})"
        await asyncio.sleep(3.0)
        r=bytes(buf)
        if r:
            cid,ln=struct.unpack_from('<HH',r,0);pl=r[4:]
            print(f"  >>> RESP cmd={cid} len={ln} payload={pl[:90]!r}",flush=True)
            if cid==1:
                print("  device_code:",dec(ak,pl.decode('ascii','replace')),flush=True);return "AUTH-SUCCESS"
            return f"resp-cmd{cid}"
        return "no-resp"
async def main(addr,n):
    modes=[(True,False),(True,True),(False,False)]  # single/noresp, single/resp, frag/noresp
    for i in range(n):
        mode=modes[i%len(modes)]
        print(f"[try {i+1}] mode={mode}",flush=True)
        try:res=await attempt(addr,mode)
        except Exception as e:res=f"err:{e.__class__.__name__}"
        print(" ->",res,flush=True)
        if res=="AUTH-SUCCESS":break
        await asyncio.sleep(1.0)
asyncio.run(main(sys.argv[1],int(sys.argv[2]) if len(sys.argv)>2 else 9))
