"""Synthetic LX requests. No music service or user media, including on-device."""
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import lx_host
import lx_personal
import lx_store
import music_library as lib
import music_online as adapter


BASE = lib.web_url("https://files.example.invalid/user/files/index.json?key=private")
META = "https://files.example.invalid/user/files/item.json"
IP = "192.168.42.17"
CODE = """/*!
 * @name Fixture
 * @library ./files/index.json?key=private
 */
const {on,send,EVENT_NAMES:E,currentScriptInfo,request} = lx
if(currentScriptInfo.rawScript.includes('key'+'=')) throw Error('disclosed binding')
on(E.request,async ({source,action,info})=>{
  const s=info.musicInfo
  if(source!=='kw'||action!=='musicUrl'||info.type!=='320k'||s.songmid!==42||
     s.meta.songId!==42||s.interval!=='02:08'||s.meta.albumName!=='Blue'||
     s._types['320k'].size!=='3.21M'||s.types[0].type!=='320k') throw Error()
  return new Promise((ok,fail)=>request("https://files.example.invalid/user/files/item.json",{},
    (err,res)=>{
      if(err||res.body.token||res.body.data.url.includes('?')) return fail(Error())
      ok(res.body.data.url)
    }))
})
send(E.inited,{sources:{kw:{type:'music',actions:['musicUrl'],qualitys:['320k']}}})
"""
ITEM = lx_store.Item("a"*32,"Fixture","","","",CODE,
                     "https://files.example.invalid/user/source.js?token=private",
                     ("local","kw","kg","tx","mg"),True)
ROW = {"name":"Forest","singer":"Fern - Moss","interval":"02:08","source":"kw",
       "id":"kw_42","token":"private","meta":{"albumName":"Blue","songId":42,
       "qualitys":[{"type":"320k","size":"3.21M","token":"private"}],
       "filePath":"/private/session","picUrl":"https://bad.example/?token=private"}}


def tracks(*rows):
    return adapter._json_tracks({"list":list(rows)}, BASE, IP, ITEM)


class LXAdapter(unittest.TestCase):
    def setUp(self):
        self.wire = self.enterContext(patch.object(lib,"_response",side_effect=AssertionError))
        self.addCleanup(self.wire.assert_not_called)

    def test_collection_alignment_and_album_search(self):
        listed = tracks(ROW,{"artist":"风","title":"远帆","album":"舟上","seconds":124,"url":"sample.wav"},
                        {"title":"Rain","url":"water.wav"})
        c = adapter.Collection("Test",listed)
        self.assertEqual(c.details,(("Fern - Moss","Forest","Blue",128),
                                    ("风","远帆","舟上",124),("","Rain","",0)))
        self.assertEqual(c.index.search("fern blue"),(0,))
        self.assertEqual(c.index.search("舟上"),(1,))
        self.assertEqual(c.index.search("zs"),(1,))
        self.assertEqual(c.labels[0],"Fern - Moss - Forest")
        self.assertNotIn("private",repr(c.details))
        public = adapter.Collection("public",(lib.Track("A - B","", "wav"),),True)
        self.assertEqual(public.details,(("A","B","CC0",0),))

    def test_native_and_flat_shapes(self):
        song, = tracks({"type":"320k","musicInfo":ROW})
        req = song.request()
        self.assertEqual((req["source"],req["action"],req["info"]["type"]),("kw","musicUrl","320k"))
        info = req["info"]["musicInfo"]
        self.assertEqual(info["singer"],"Fern - Moss")
        self.assertEqual(info["meta"]["songId"],42)
        self.assertEqual(info["songmid"],42)
        self.assertEqual(info["interval"],"02:08")
        self.assertEqual(info["meta"]["qualitys"],info["types"])
        self.assertEqual(info["_types"]["320k"],{"size":"3.21M"})
        self.assertNotIn("private",json.dumps(req))
        info["meta"]["songId"] = "tampered"
        self.assertEqual(song.request()["info"]["musicInfo"]["meta"]["songId"],42)

    def test_platform_fields_and_local_null(self):
        tx,kg,mg,local = tracks(
            dict(source="tx",name="A",singer="B",songmid="foobar",albumId=8,songId=12,
                 albumMid="bar",strMediaMid="media",albumName="b",duration=132,
                 types=[{"type":"flac","size":"22.1MB"}]),
            dict(source="kg",title="A",artist="B",id=18,hash="ABC123",albumAudioId="x",
                 _types={"320k":{"hash":"BCD234","secret":"private"}}),
            dict(source="mg",title="A",artist="B",copyrightId="foo",lrcUrl="private"),
            dict(title="A",artist="B",id="track1",ext="flac",filePath="/private/home"))
        m = tx.request()["info"]["musicInfo"]
        self.assertEqual((m["songId"],m["meta"]["id"],m["meta"]["songId"]),(12,12,"foobar"))
        self.assertEqual((m["strMediaMid"],m["albumMid"],m["albumId"]),("media","bar",8))
        self.assertEqual((tx.quality,tx.ext,m["interval"]),("flac","flac","02:12"))
        k = kg.request()["info"]["musicInfo"]
        self.assertEqual(k["meta"]["hash"],"ABC123")
        self.assertEqual(k["meta"]["_qualitys"]["320k"],dict(hash="BCD234",size=None))
        self.assertEqual(mg.request()["info"]["musicInfo"]["copyrightId"],"foo")
        self.assertIsNone(local.request()["info"]["type"])
        for track in (tx,kg,mg,local):
            self.assertNotIn("private",repr(track.request()))

    def test_binding_precedence_and_invalid_location(self):
        binding = "https://library.example.invalid/home/index.json?key=private"
        self.assertEqual(adapter.location(ITEM),BASE.geturl())
        overrides = SimpleNamespace(binding=binding,code=CODE,url=ITEM.url)
        self.assertEqual(adapter.location(overrides),binding)
        overrides.binding = "file:///private"
        self.assertEqual(adapter.location(overrides),"")

    def test_reject_invalid_ids_fields_and_unknown_quality(self):
        sample = dict(title="A",artist="B",source="kw",id="1")
        for values in (dict(artist="https://bad.example/"),dict(id="../private"),dict(id=True),
                       dict(quality="bad"),dict(types=[dict(type="128k")],quality="320k"),
                       dict(meta={"albumName":"token=private"}),dict(types=[{}]*9)):
            with self.subTest(values=values),self.assertRaises(lib.LibraryError):
                tracks({**sample,**values})

    def test_block_unbound_and_external_metadata_before_io(self):
        track, = tracks(ROW)
        scope = adapter._Resolution(track)
        for url in ("https://other.example.invalid/user/files/item.json",
                    "https://files.example.invalid/user/private.json",META+"?query=private",
                    META.replace("item","%2e%2e/item"),META.replace("item","sub%2fitem")):
            with self.subTest(url=url),self.assertRaises(lib.LibraryError):
                scope.metadata(url,lambda:False)
        with patch.object(lib,"metadata",return_value={"url":"../../private.mp3"}):
            with self.assertRaises(lib.LibraryError):
                scope.metadata(META,lambda:False)

    def test_scoped_json_signed_reply_does_not_enter_guest(self):
        track, = tracks(ROW)
        def fake(code,request,scope,cancelled):
            data = scope.metadata(META,cancelled)
            self.assertNotIn("private",repr(data))
            self.assertNotIn("private",repr(request))
            return data["data"]["url"]
        data = {"token":"private","data":{"url":"dir/a.mp3?key=private"}}
        with patch.object(lx_personal,"active",return_value=ITEM), \
                patch.object(lib,"metadata",return_value=data) as read, \
                patch.object(lx_host,"run",side_effect=fake):
            result = track.resolve(lambda:False)
            self.assertEqual(read.call_args.kwargs["pinned"],IP)
            self.assertEqual(result._ip,IP)
            self.assertTrue(result.url.endswith("/user/files/dir/a.mp3?key=private"))
            self.assertNotIn("private",repr(result))
            self.assertEqual(track.metadata(META,lambda:False),{})

    def test_switched_binding_rejects_late_resolution(self):
        track, = tracks(ROW)
        with patch.object(lx_personal,"active",side_effect=[ITEM,replace(ITEM,enabled=False)]), \
                patch.object(lx_host,"run",return_value="demo.mp3"):
            with self.assertRaises(lib.LibraryError):
                track.resolve(lambda:False)

    @unittest.skipUnless(lx_host.ENGINE.is_file(),"requires isolated box runtime")
    def test_real_guest_catalogue_protocol(self):
        track, = tracks(ROW)
        data = {"token":"private","data":{"url":"demo.mp3?key=private"}}
        with patch.object(lx_personal,"active",return_value=ITEM), \
                patch.object(lib,"metadata",return_value=data) as get:
            result = track.resolve(lambda:False)
            self.assertTrue(result.url.endswith("/user/files/demo.mp3?key=private"))
            self.assertEqual(get.call_args.kwargs["pinned"],IP)


if __name__=="__main__":
    unittest.main()

