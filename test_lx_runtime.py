"""Offline (loopback only) LX ABI, timeout and lifecycle checks using only synthetic scripts."""
import http.server
import json
import os
import socket
import threading
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

import lx_host as host
import music_library as lib

HEADER = """/**
 * @name Offline Probe
 * @author Test
 * @version 1.1
 * @description Simulated user library
 */
"""
SCRIPT = HEADER + """
const {on,send,EVENT_NAMES:E,currentScriptInfo:m,request,utils} = window.lx;
if (globalThis.lx.env!=='desktop' || m.name!=='Offline Probe' || !m.rawScript.includes('@name'))
    throw Error('metadata');
if (typeof process!=='undefined' || typeof require!=='undefined' || typeof fetch!=='undefined')
    throw Error('host objects');
on(E.request, async ({action,info}) => {
    if (action==='musicUrl') return 'https://library.invalid/sample.wav';
    if (action==='lyric') return {lyric:'[00:00.01]'+info.musicInfo.name};
    if (action==='pic') return 'https://library.invalid/cover.jpg';
    throw Error();
});
setTimeout(()=>send(E.inited,{sources:{
    local:{type:'music',actions:['musicUrl','lyric','pic'],qualitys:[]},
    kw:{type:'music',actions:['musicUrl'],qualitys:['128k']}}}),10);
"""
REQUEST = dict(source="local", action="lyric", info={"musicInfo":{"name":"Synthetic"}})


def _http_fixture(case):
    """Use a real HTTP exchange without binding to, or contacting, a LAN."""
    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.update(path=self.path, header=self.headers.get("X-Probe"), body=raw.decode())
            payload = json.dumps({"query": self.path, "header": self.headers.get("X-Probe")}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def log_message(self, *args):
            pass

    server = case.enterContext(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler))
    thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
    thread.start()
    case.addCleanup(thread.join, 1)
    case.addCleanup(server.shutdown)
    # The library rejects loopback URLs. Keep that policy and the HTTP stack
    # intact, redirecting only this synthetic destination in the test transport.
    target = ("192.168.254.42", server.server_port)

    class FixtureSocket(socket.socket):
        def connect(self, address):
            case.assertEqual(address, target)
            return super().connect(server.server_address)

    transport = SimpleNamespace(**vars(socket))
    transport.socket = FixtureSocket
    case.enterContext(patch.object(lib, "socket", transport))
    return "http://%s:%d/probe" % target, server, seen


class RequestTests(unittest.TestCase):
    def test_local_http_fixture_and_loopback_policy(self):
        url, server, seen = _http_fixture(self)
        spec = {"method": "POST", "headers": {"X-Probe": "test"}, "body": "ok"}
        deadline = time.monotonic() + 3
        local = "http://127.0.0.1:%d/probe" % server.server_port
        with self.assertRaises(lib.LibraryError):
            lib.web_url(local)
        self.assertFalse(host._net_call(local, spec, lambda: False, deadline)["ok"])
        self.assertFalse(seen)
        response = host._net_call(url + "?q=1", spec, lambda: False, deadline)
        self.assertTrue(response["ok"])
        self.assertEqual(response["body"], {"query": "/probe?q=1", "header": "test"})
        self.assertEqual(seen, {"path": "/probe?q=1", "header": "test", "body": "ok"})


class HeaderTests(unittest.TestCase):
    def test_accept_preserved_header_without_relaxing_required_fields(self):
        preserved = SCRIPT.replace("/**", "/*!", 1)
        for code in (preserved, "\ufeff \n" + preserved.replace("\n", "\r\n")):
            self.assertEqual(host.header(code), host.header(SCRIPT))
        for bad in ("/*! @author test */", "let i=0;\n"+preserved, "/*! unclosed"):
            with self.assertRaises(host.ScriptError):
                host.header(bad)

    def test_limits_and_format_before_launch(self):
        self.assertEqual(host.header(SCRIPT)["name"],"Offline Probe")
        with patch.object(host.subprocess,"Popen") as proc:
            for value in ("not js", "/** @author x */", HEADER + "\0", HEADER + "甲" * 180000):
                with self.assertRaises(host.ScriptError):
                    host.run(value)
            with self.assertRaises(host.ScriptError):
                host.run(SCRIPT,cancelled=lambda:True)
            proc.assert_not_called()


@unittest.skipUnless(host.ENGINE.is_file() and getattr(os,"getuid",lambda:1)()==0, "RK3528 worker")
class WorkerTests(unittest.TestCase):
    def test_preservation_marker_reaches_the_guest_unchanged(self):
        code = SCRIPT.replace("/**", "/*!", 1).replace(
            "if (globalThis.lx.env", "if (!m.rawScript.startsWith('/*!') || globalThis.lx.env")
        self.assertEqual(host.run(code)["platforms"], ["local","kw"])

    def test_launch_callbacks_and_reap(self):
        self.assertEqual(host.run(SCRIPT)["platforms"],["local","kw"])
        self.assertEqual(host.run(SCRIPT,REQUEST)["lyric"],"[00:00.01]Synthetic")
        both = host.run(SCRIPT, {**REQUEST,"actions":["lyric","pic"]})
        self.assertEqual(both["pic"],"https://library.invalid/cover.jpg")
        self.assertEqual(both["lyric"]["lyric"],"[00:00.01]Synthetic")

    def test_utilities_and_metadata_bridge(self):
        helper = """
    const {buffer:b,zlib:z,crypto:c}=utils;
    const test=b.from('模拟');
    const decoded=await z.inflate(await z.deflate(test));
    if (b.bufToString(decoded)!=='模拟' || c.md5('abc').length!==32 || c.randomBytes(4).length!==4)
      throw Error('conversion');
    return await new Promise((ok,err)=>request('https://library.invalid/details.json',
      {method:'GET'},(e,resp,body)=>e?err(e):ok(resp.body)));
"""
        script=SCRIPT.replace("    if (action==='musicUrl')",helper+"\n    if (action==='musicUrl')")
        track=lib.Track("Synthetic","https://library.invalid/sample.wav","wav","192.0.2.7")
        with patch.object(lib,"metadata",return_value={"demo":True}) as get:
            self.assertEqual(host.run(script,REQUEST,track),{"demo":True})
            self.assertEqual(get.call_args.kwargs["pinned"],track._ip)
            get.reset_mock()
            with self.assertRaises(host.ScriptError):
                host.run(script,REQUEST)
            get.assert_not_called()

    def test_script_network_request_and_aes_helper(self):
        import subprocess
        url, server, seen = _http_fixture(self)
        key = b"0123456789abcdef"
        expected = subprocess.run(
            ["/usr/bin/openssl", "enc", "-aes-128-ecb", "-K", key.hex()],
            input=b"hello world", capture_output=True, check=True).stdout.hex()
        script = (HEADER + """
const {on,send,EVENT_NAMES:E,request,utils}=window.lx;
on(E.request,async ({action}) => {
  if (action!=='musicUrl') throw Error('action');
  const key=utils.buffer.from('0123456789abcdef');
  const cipher=utils.crypto.aesEncrypt('hello world','aes-128-ecb',key,'');
  const hex=utils.buffer.bufToString(cipher,'hex');
  if (hex!=='EXPECTED') throw Error('aes');
  return await new Promise((ok,err)=>{
    request('URL?q=1',{method:'POST',headers:{'X-Probe':'net','Content-Type':'application/json'},body:JSON.stringify({hex})},
      (e,resp,body)=>{
        if (e) return err(e);
        if (resp.statusCode!==200 || resp.body!==body || body.header!=='net' || body.query!=='/probe?q=1'
            || resp.headers['content-type'].indexOf('application/json')!==0) return err(Error('resp'));
        ok(body.query);
      });
  });
});
setTimeout(()=>send(E.inited,{sources:{kw:{type:'music',actions:['musicUrl'],qualitys:['128k']}}}),10);
""").replace("EXPECTED", expected).replace("URL", url)
        request = dict(source="kw", action="musicUrl", info={})
        self.assertEqual(host.run(script, request, None, network=True), "/probe?q=1")
        self.assertEqual(seen["path"], "/probe?q=1")
        self.assertEqual(seen["header"], "net")
        self.assertEqual(json.loads(seen["body"])["hex"], expected)
        server.shutdown()
        server.server_close()
        with self.assertRaisesRegex(host.ScriptError, "无法连接音源服务"):
            host.run(script, request, None, network=True)

    def test_abnormal_programs_cannot_keep_running(self):
        for src in ("while(true){}", "const x=new Uint8Array(100000000)", "throw Error('private-demo')",
                    "Promise.resolve().then(function f(){return Promise.resolve().then(f)})"):
            start=time.monotonic()
            with self.assertRaises(host.ScriptError) as err:
                host.run(HEADER+src)
            self.assertNotIn("private-demo",str(err.exception))
            self.assertLess(time.monotonic()-start,5.0)
        started=time.monotonic()
        with self.assertRaises(host.ScriptError):
            host.run(HEADER+"while(true){}",cancelled=lambda:time.monotonic()-started>.2)
        self.assertLess(time.monotonic()-started,1.6)
        self.assertEqual(host.run(SCRIPT)["version"],"1.1")


if __name__ == "__main__":
    unittest.main()

