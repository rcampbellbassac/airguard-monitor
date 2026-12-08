import asyncio,struct,json,hashlib,sys,uuid,base64
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad,unpad
from bleak import BleakClient,BleakScanner
AAAA_TX="0000bbb0-0000-1000-8000-00805f9b34fb"; RX="0000bbb1-0000-1000-8000-00805f9b34fb"
IVB=b"0000000000000000"
APP_UUID="12345678-1234-1234-1234-1234567890ab"   # FIXED so we can crack the key
md5=lambda b:hashlib.md5(b).digest()
enc=lambda key,p:base64.b64encode(AES.new(key,AES.MODE_CBC,IVB).encrypt(pad(p.encode(),16))).decode()
fr=lambda c,d=b"":struct.pack('<HH',c,len(d))+d
def try_keys(apikey,did,ct_b64):
    ct=base64.b64decode(ct_b64); akdec=base64.b64decode(apikey) if len(apikey)%4==0 else b""
    cands={"MD5(apikey)":md5(apikey.encode()),"MD5(app_uuid)":md5(APP_UUID.encode()),
      "MD5(apikey+app_uuid)":md5((apikey+APP_UUID).encode()),"MD5(app_uuid+apikey)":md5((APP_UUID+apikey).encode()),
      "MD5(deviceid)":md5(did.encode()),"MD5(apikey+did)":md5((apikey+did).encode()),
      "MD5(apikeydecoded)":md5(akdec) if akdec else b"",
      "apikeydecoded[:16]":akdec[:16] if len(akdec)>=16 else b""}
    out=[]
    for kn,key in cands.items():
        if len(key)!=16: continue
        for ivn,iv in (("ascii0",IVB),("zero",bytes(16))):
            pt=AES.new(key,AES.MODE_CBC,iv).decrypt(ct)
            try:
                u=unpad(pt,16).decode('utf-8'); out.append(f"  *** PADOK key={kn} iv={ivn}: {u!r}")
            except Exception: pass
    return out
async def run(addr):
    dev=await BleakScanner.find_device_by_address(addr,timeout=15.0)
    if not dev: print("no-adv"); return
    buf=bytearray(); allrx=[]
    def cb(h,d): buf.extend(bytes(d)); allrx.append((h,bytes(d))); print(f"   NOTIFY[{h}]: {bytes(d).hex()}",flush=True)
    async with BleakClient(dev,timeout=20.0) as c:
        try:
            if hasattr(c,"_backend") and hasattr(c._backend,"_acquire_mtu"):
                await c._backend._acquire_mtu()
        except Exception as e: print("  mtu-neg fail",e,flush=True)
        print("connected mtu",getattr(c,'mtu_size','?'),flush=True)
        # subscribe every notify-capable char
        notif=[]
        for s in c.services:
            for ch in s.characteristics:
                props=",".join(ch.properties)
                print(f"  char {ch.uuid} [{props}]",flush=True)
                if "notify" in ch.properties or "indicate" in ch.properties:
                    try: await c.start_notify(ch.uuid,cb); notif.append(ch.uuid)
                    except Exception as e: print("   (notify fail)",e)
        print("subscribed:",notif,flush=True)
        async def send(cmd,data=b"",wait=2.5):
            buf.clear()
            pkt=fr(cmd,data)
            for i in range(0,len(pkt),20):
                await c.write_gatt_char(AAAA_TX,pkt[i:i+20],response=False); await asyncio.sleep(0.03)
            await asyncio.sleep(wait); return bytes(buf)
        # getDeviceInfo
        r=await send(9)
        if len(r)<6: print("no devinfo, abort"); return
        p=r[4:]; dl=p[0]; did=p[1:1+dl].decode(); o=1+dl; al=p[o]; apikey=p[o+1:o+1+al].decode()
        print(f"deviceid={did} apikey=<{al}B>",flush=True)
        # auth cmd0 (fixed app_uuid)
        pt=json.dumps({"app_uuid":APP_UUID,"device_uuid":""},separators=(',',':'))
        key_api=md5(apikey.encode())
        r=await send(0,enc(key_api,pt).encode('ascii'),wait=3.0)
        if len(r)>=4:
            cid,ln=struct.unpack_from('<HH',r,0); dc=r[4:4+ln] if ln else r[4:]
            print(f"AUTH resp cmd={cid} len={ln} device_code_b64={dc!r}",flush=True)
            if cid==1:
                dcs=dc.decode('ascii','replace')
                print("  trying to crack device_code key...",flush=True)
                hits=try_keys(apikey,did,dcs)
                for h in hits: print(h,flush=True)
                if not hits: print("  (no key variant decrypted device_code)",flush=True)
                # passive listen window for spontaneous data
                print("  listening 8s for spontaneous notifications...",flush=True)
                buf.clear(); await asyncio.sleep(8.0)
                # try confirmAuth cmd2 with device_uuid candidates
                for duid in ("",did):
                    cpt=json.dumps({"app_uuid":APP_UUID,"device_uuid":duid},separators=(',',':'))
                    r2=await send(2,enc(key_api,cpt).encode('ascii'),wait=3.0)
                    if len(r2)>=4:
                        c2,l2=struct.unpack_from('<HH',r2,0)
                        print(f"  CONFIRM(duid={duid!r}) resp cmd={c2} len={l2} payload={r2[4:4+l2]!r}",flush=True)
                # final long listen
                print("  final 12s listen for any measurement push...",flush=True)
                buf.clear(); await asyncio.sleep(12.0)
        print("total notifications:",len(allrx),flush=True)
asyncio.run(run(sys.argv[1]))
