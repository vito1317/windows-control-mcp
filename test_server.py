"""Smoke test：透過 stdio 連上 server，只對自己開的測試視窗送輸入。"""
import asyncio, json, subprocess, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = str(Path(__file__).with_name("server.py"))
TITLE = "wcmcp-smoke-test"
GUI = f'''
import tkinter as tk
r=tk.Tk(); r.title("{TITLE}"); r.geometry("400x200+200+200")
e=tk.Entry(r); e.pack(fill="both",expand=True); e.focus_set()
def done(_): print(ascii(e.get()),flush=True); r.destroy()
e.bind("<Return>",done); r.after(30000,r.destroy); r.mainloop()
'''

async def main():
    async with stdio_client(StdioServerParameters(command=sys.executable, args=[SERVER],
                                                  env={"WINDOWS_CONTROL_AUTO_UPDATE": "0"})) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            print("tools:", len((await s.list_tools()).tools))

            async def call(name, **kw):
                res = await s.call_tool(name, kw)
                err = getattr(res, "isError", getattr(res, "is_error", False))
                assert not err, (name, res.content)
                return res.content

            print((await call("get_screen_info"))[0].text)
            shot = await call("screenshot")
            assert [c.type for c in shot] == ["text", "image"], shot
            print(shot[0].text)
            await call("list_windows"); await call("list_processes", limit=3)
            out = json.loads((await call("run_powershell", command="'中文 ok'"))[0].text)
            assert out["stdout"].strip() == "中文 ok", out

            old = (await call("get_clipboard"))[0].text
            if old:  # 只有原本是文字時才測，避免蓋掉圖片/檔案
                await call("set_clipboard", text="剪貼簿 test")
                got = (await call("get_clipboard"))[0].text
                await call("set_clipboard", text=old)
                assert got == "剪貼簿 test", ascii(got)
                print("clipboard ok")
            else:
                print("clipboard skipped (no text)")

            gui = subprocess.Popen([sys.executable, "-c", GUI], stdout=subprocess.PIPE, text=True)
            try:
                for _ in range(40):  # 等測試視窗出現
                    await asyncio.sleep(0.25)
                    if TITLE in "".join(c.text for c in await call("list_windows", filter=TITLE)):
                        break
                await call("focus_window", title=TITLE)
                await call("mouse_click", x=400, y=320)
                await asyncio.sleep(.3)
                active = json.loads((await call("get_active_window"))[0].text)
                assert active["title"] == TITLE, active
                await call("type_text", text="Hello 你好")
                win = json.loads((await call("read_window", title=TITLE))[0].text)
                assert win["window"] == TITLE, win
                ocr = json.loads((await call("ocr_screen", left=200, top=200, width=420, height=260))[0].text)
                assert "Hello" in " ".join(line["text"] for line in ocr["lines"]), ocr
                print("read_window/ocr ok")
                await call("press_keys", keys="enter")
                got = await asyncio.to_thread(gui.stdout.readline)
                assert got.strip() == ascii("Hello 你好"), got
                print("focus/click/type/press ok")
            finally:
                gui.kill()
    print("ALL OK")

asyncio.run(main())
