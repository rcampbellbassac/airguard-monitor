import asyncio,sys,json,struct,base64
import coolkit_ble as ck
APP_UUID="12345678-1234-1234-1234-1234567890ab"
async def main(addr):
    for i in range(12):
        print(f"[try {i+1}]",flush=True)
        try:
            client,did,apikey,dc=await ck.connect_and_auth(addr,app_uuid=APP_UUID)
        except Exception as e:
            print("  ",e,flush=True); await asyncio.sleep(1.0); continue
        print(f"  AUTH OK deviceid={did} device_code={dc}",flush=True)
        hits=ck.try_keys(apikey,did,APP_UUID,dc)
        for label,ivn,txt in hits: print(f"  *** device_code CRACKED key={label} iv={ivn}: {txt!r}",flush=True)
        if not hits: print("  device_code: no key variant worked (captured for offline work)",flush=True)
        # listen for spontaneous push on bbb1
        got=bytearray()
        def cb(_,d):
            got.extend(bytes(d)); print("   PUSH:",bytes(d).hex(),flush=True)
        await client.start_notify(ck.RX,cb)
        print("  listening 10s for measurement push...",flush=True)
        await asyncio.sleep(10.0)
        # try confirmAuth cmd2
        for duid in ("",did):
            pt=json.dumps({"app_uuid":APP_UUID,"device_uuid":duid},separators=(",",":"))
            got.clear()
            try:
                await ck.write_frame(client,ck.frame(2,ck.encode_crypt(apikey,pt).encode()))
                await asyncio.sleep(3.0)
                if got:
                    c2,l2,p2=ck.parse_frame(bytes(got))
                    print(f"  CONFIRM duid={duid!r} -> cmd={c2} len={l2} payload={p2!r}",flush=True)
                    try: print("    confirm decrypt:",ck.decode_crypt(apikey,p2.decode('ascii','replace')),flush=True)
                    except Exception as e: print("    (confirm not decryptable:",e,")",flush=True)
                else: print(f"  CONFIRM duid={duid!r}: no reply",flush=True)
            except Exception as e: print("  confirm err",e,flush=True)
        print("  final 10s listen...",flush=True)
        got.clear(); await asyncio.sleep(10.0)
        try: await client.disconnect()
        except: pass
        return
    print("exhausted retries without auth",flush=True)
asyncio.run(main(sys.argv[1]))
