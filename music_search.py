"""Offline title/artist search. Build once per library, then query in memory.

The display name and each additional alias are independent fields. Spaces
separate unordered terms; a change between Han and Latin input also separates
terms, so e.g. 周jl live works without a space before the initials.
"""
from bisect import bisect_right
import re
import unicodedata


# Level-one GB2312 is ordered by pronunciation. Derive cutoffs from its
# actual first characters; level two is ordered by radical, not by pinyin.
_LETTERS = "abcdefghjklmnopqrstwxyz"
_STARTS = tuple(ch.encode("gb2312") for ch in "啊芭擦搭蛾发噶哈击喀垃妈拿哦啪期然撒塌挖昔压匝")
_END = "座".encode("gb2312")

# A small set of common title/name variants. Unlisted characters still
# match literally. No IME initialization or local/remote dictionary reads.
_VARIANTS = {
    pair[0]: pair[1] for pair in """
    倫伦 陳陈 孫孙 張张 學学 劉刘 華华 榮荣 鄧邓 黃黄 駒驹 謙谦
    麗丽 愛爱 來来 風风 夢梦 雲云 時时 間间 從从 離离 遠远 後后
    這这 樣样 話话 許许 諾诺 裡里 裏里 兩两 開开 過过 還还 無无
    們们 聽听 說说 萬万 個个 聲声 飛飞 樂乐 與与 紅红 約约 雙双
    會会 憶忆 陽阳 陰阴 體体 滿满 島岛 藍蓝 東东 灣湾 廣广 邊边
    誰谁 運运 氣气 歸归 燦灿 爛烂 塵尘 戀恋 溫温 帶带 進进 請请
    對对 尋寻 讓让 見见 長长 變变 綠绿 鄉乡 燈灯 網网 兒儿 歲岁
    難难 為为 寫写 願愿 麼么 靈灵 頭头 達达 機机 簡简 劃划 親亲
    國国 動动 馬马 記记 詩诗 總总 別别 錯错 錢钱 禮礼 葉叶 種种
    戲戏 醫医 鐘钟 鍾钟 隱隐 緩缓 畢毕 燒烧 寶宝 橋桥 爭争 擁拥
    靜静 貝贝 煙烟 寧宁 結结 輸输 絕绝 當当 選选 處处 獨独 園园
    經经 電电 堅坚 談谈 獲获 龍龙 門门 遊游 傷伤 較较 繼继 歡欢
    牆墙 斷断 終终 殘残 漸渐 賴赖 輕轻 問问 車车 牽牵 壞坏 紙纸
    鏡镜 緣缘 續续 轉转 聖圣 單单 慶庆 滅灭 鋼钢 鳳凤 覺觉 給给
    團团 號号 戰战 觀观 聯联 視视 語语 線线 將将 軍军 熱热 閃闪
    爺爷 書书 臺台 貴贵 淚泪 曖暧 壽寿 連连 曉晓 現现 隊队 鄭郑
    蘇苏 羅罗 費费 鄺邝 謝谢 關关 蔣蒋 蕭萧 齊齐 傑杰 楊杨 藝艺
    鄒邹 譚谭 劍剑 銀银 錄录 該该 媽妈 場场 墻墙 發发 髮发 緊紧
    調调 獻献 試试 聰聪 極极 隨随 際际 預预 認认 崗岗 貓猫 師师
    讀读 紀纪 詞词 響响 頌颂 漢汉 眾众 簽签 醜丑 點点 劇剧 節节
    畫画 傳传 貼贴 嘆叹 跡迹 歷历 黨党 韻韵 賀贺 霧雾 膚肤 趙赵
    魚鱼 夠够 闊阔 輝辉 蘭兰 朧胧 婁娄 蓮莲 輪轮 嫻娴 沒没 颱台
    瑋玮 強强 綺绮 鋒锋 瀧泷 擊击 鄔邬 靚靓 潔洁 彎弯 執执 舊旧
    歎叹 淺浅 練练 禱祷 飄飘 於于 蘋苹 億亿 員员 帥帅 閉闭 題题
    優优 郵邮 並并 聞闻 贈赠 啟启 遲迟 涼凉 異异 順顺 勻匀 專专
    頂顶 實实 屬属 復复 顏颜 導导 詠咏 僅仅 闕阙
    """.split()
}
_FOLD = str.maketrans(_VARIANTS)
_EXTRA = {
    ch: initial for initial, chars in {
        "b": "璧", "c": "宸岑婵丞琛", "f": "斐馥霏", "h": "晗泓桦皓昊珩",
        "j": "婧瑾珺筠璟迦", "k": "珂恺", "l": "岚璐珑泷翎俪", "m": "淼茉沐",
        "p": "璞", "q": "倩绮琦祺亓芊阙", "r": "睿芮", "s": "嵩姗笙甦",
        "t": "婷霆", "w": "玮薇雯炜", "x": "娴萱馨昕曦璇炫骁晞潇筱",
        "y": "奕轶烨怡玥瑜翊懿谕妍", "z": "喆梓芷钊祉",
    }.items() for ch in chars
}
# Store polyphonic characters once instead of expanding 2**N possible names.
_READINGS = {
    "乐": "ly", "长": "cz", "重": "zc", "行": "xh", "朝": "cz", "单": "ds",
    "调": "dt", "弹": "dt", "曾": "zc", "藏": "cz", "传": "cz", "茜": "qx",
    "降": "jx", "仇": "cq", "解": "jx", "厦": "sx", "便": "bp", "区": "qo",
    "盛": "sc", "参": "cs", "宿": "sx", "沈": "sc", "靓": "lj",
}
_PRIMARY = str.maketrans({ch: pair[0] for ch, pair in _READINGS.items()})
_ALTERNATE = str.maketrans({ch: pair[1] for ch, pair in _READINGS.items()})
_POLY = re.compile("[" + "".join(_READINGS) + "]")
_TERMS = re.compile(r"[a-z0-9]+|[^a-z0-9]+")


def _fold(text):
    text = unicodedata.normalize("NFKD", text).casefold().translate(_FOLD)
    return "".join(ch for ch in text if ch.isalnum())


def _initial(ch):
    if ch in _READINGS:
        return ch
    code = ch.encode("gb2312", errors="ignore")
    if _STARTS[0] <= code <= _END:
        return _LETTERS[bisect_right(_STARTS, code) - 1]
    return _EXTRA.get(ch, ch)


class Index:
    """Read-only index. Return original track indexes, including duplicates."""

    def __init__(self, tracks: tuple[str, ...], aliases=()):
        if aliases and len(aliases) != len(tracks):
            raise ValueError("aliases must have one entry per track")
        fields = []
        for i, name in enumerate(tracks):
            value = _fold(name)
            if aliases and aliases[i]:
                value += "\0" + _fold(aliases[i])
            fields.append(value)
        # Compute each initial once, never per keystroke. Keep ambiguous
        # characters in the phonetic key so each can match either reading.
        chars = set("".join(fields))
        table = str.maketrans({ch: _initial(ch) for ch in chars if not ch.isascii()})
        keys = []
        self._mixed = {}
        mixed_chars = set()
        for i, value in enumerate(fields):
            spelling = value.translate(table)
            chars = _POLY.findall(spelling)
            if not chars:
                keys.append(value if value == spelling else value + "\0" + spelling)
                continue
            # Two literal lookups cover either pronunciation of a single
            # polyphone. Only mixed readings in the same term need a pattern.
            keys.append("\0".join((value, spelling.translate(_PRIMARY),
                                   spelling.translate(_ALTERNATE))))
            if len(chars) > 1:
                self._mixed[i] = spelling
                mixed_chars.update(chars)
        self._primary = {_READINGS[ch][0] for ch in mixed_chars}
        self._alternate = {_READINGS[ch][1] for ch in mixed_chars}
        self._classes = {
            c: "[" + c + "".join(ch for ch in mixed_chars if c in _READINGS[ch]) + "]"
            for c in self._primary | self._alternate
        }
        # A quick substring check rules out impossible mixed readings before
        # matching character classes, even in long titles full of polyphones.
        self._mask = str.maketrans({c: "*" for c in mixed_chars | self._primary | self._alternate})
        self._coarse = {i: spelling.translate(self._mask) for i, spelling in self._mixed.items()}
        self._keys = tuple(keys)
        self._all = tuple(range(len(tracks)))
        self._max = max(map(len, fields), default=0)

    def search(self, query: str) -> tuple[int, ...]:
        terms = {term for word in query.split() for term in _TERMS.findall(_fold(word))}
        hits = self._all
        for term in sorted(terms, key=len, reverse=True):
            if not hits or len(term) > self._max:
                return ()
            if (len(term) < 2 or not term.isascii() or self._primary.isdisjoint(term)
                    or self._alternate.isdisjoint(term)):
                hits = tuple(i for i in hits if term in self._keys[i])
            else:
                # Input is alphanumeric only. Each class matches one character.
                match = re.compile("".join(self._classes.get(c, c) for c in term)).search
                coarse = term.translate(self._mask)
                hits = tuple(i for i in hits if term in self._keys[i] or
                             (coarse in self._coarse.get(i, "") and match(self._mixed[i])))
        return hits
