#!/usr/bin/env python3
"""Offline IME. Run with --build-index once after installing/updating Pinyin2Hanzi."""
from contextlib import closing
import json
import os
from pathlib import Path
import tempfile

from Pinyin2Hanzi import DefaultDagParams, dag, is_pinyin, simplify_pinyin

try:
    import sqlite3
except ImportError:
    sqlite3 = None  # A minimal Python image can still use the original dictionaries.

INDEX_PATH = Path(__file__).resolve().with_name("pinyin-index.sqlite3")
INDEX_VERSION = 1
_dag_params = None
_rime = None
_ALL_SYLLABLES = [
    "a","ai","an","ang","ao","ba","bai","ban","bang","bao","bei","ben","beng","bi","bian","biao","bie","bin","bing","bo","bu",
    "ca","cai","can","cang","cao","ce","cen","ceng","cha","chai","chan","chang","chao","che","chen","cheng","chi","chong","chou","chu","chua","chuai","chuan","chuang","chui","chun","chuo","ci","cong","cou","cu","cuan","cui","cun","cuo",
    "da","dai","dan","dang","dao","de","dei","den","deng","di","dia","dian","diao","die","ding","diu","dong","dou","du","duan","dui","dun","duo",
    "e","ei","en","eng","er",
    "fa","fan","fang","fei","fen","feng","fo","fou","fu",
    "ga","gai","gan","gang","gao","ge","gei","gen","geng","gong","gou","gu","gua","guai","guan","guang","gui","gun","guo",
    "ha","hai","han","hang","hao","he","hei","hen","heng","hong","hou","hu","hua","huai","huan","huang","hui","hun","huo",
    "ji","jia","jian","jiang","jiao","jie","jin","jing","jiong","jiu","ju","juan","jue","jun",
    "ka","kai","kan","kang","kao","ke","ken","keng","kong","kou","ku","kua","kuai","kuan","kuang","kui","kun","kuo",
    "la","lai","lan","lang","lao","le","lei","leng","li","lia","lian","liang","liao","lie","lin","ling","liu","lo","long","lou","lu","luan","lue","lun","luo","lv",
    "ma","mai","man","mang","mao","me","mei","men","meng","mi","mian","miao","mie","min","ming","miu","mo","mou","mu",
    "na","nai","nan","nang","nao","ne","nei","nen","neng","ni","nian","niang","niao","nie","nin","ning","niu","nong","nou","nu","nuan","nue","nun","nuo","nv",
    "o","ou",
    "pa","pai","pan","pang","pao","pei","pen","peng","pi","pian","piao","pie","pin","ping","po","pou","pu",
    "qi","qia","qian","qiang","qiao","qie","qin","qing","qiong","qiu","qu","quan","que","qun",
    "ran","rang","rao","re","ren","reng","ri","rong","rou","ru","rua","ruan","rui","run","ruo",
    "sa","sai","san","sang","sao","se","sen","seng","sha","shai","shan","shang","shao","she","shei","shen","sheng","shi","shou","shu","shua","shuai","shuan","shuang","shui","shun","shuo","si","song","sou","su","suan","sui","sun","suo",
    "ta","tai","tan","tang","tao","te","tei","teng","ti","tian","tiao","tie","ting","tong","tou","tu","tuan","tui","tun","tuo",
    "wa","wai","wan","wang","wei","wen","weng","wo","wu",
    "xi","xia","xian","xiang","xiao","xie","xin","xing","xiong","xiu","xu","xuan","xue","xun",
    "ya","yan","yang","yao","ye","yi","yin","ying","yo","yong","you","yu","yuan","yue","yun",
    "za","zai","zan","zang","zao","ze","zei","zen","zeng","zha","zhai","zhan","zhang","zhao","zhe","zhei","zhen","zheng","zhi","zhong","zhou","zhu","zhua","zhuai","zhuan","zhuang","zhui","zhun","zhuo","zi","zong","zou","zu","zuan","zui","zun","zuo",
]
_SYLLABLE_SET = set(_ALL_SYLLABLES)

def _sources():
    # pwd() knows where the installed package keeps its data. Avoid running
    # DefaultDagParams.__init__, which eagerly parses both large dictionaries.
    data = Path(DefaultDagParams.__new__(DefaultDagParams).pwd()) / "data"
    return (data / "dag_char.json", data / "dag_phrase.json")


def _signature(sources):
    stats = [path.stat() for path in sources]
    return json.dumps([INDEX_VERSION, [(s.st_size, s.st_mtime_ns) for s in stats]])


def build_index():
    """Build off to the side. A failed rebuild leaves the previous index intact."""
    if sqlite3 is None:
        raise RuntimeError("Python 缺少 sqlite3，仍可使用原始拼音词库")
    sources = _sources()
    signature = _signature(sources)
    fd, name = tempfile.mkstemp(prefix=".pinyin-", suffix=".sqlite3", dir=INDEX_PATH.parent)
    os.close(fd)
    tmp = Path(name)
    counts = []
    try:
        with closing(sqlite3.connect(tmp)) as db:
            db.execute("CREATE TABLE metadata (signature TEXT NOT NULL)")
            db.execute("CREATE TABLE entries (kind INTEGER, py TEXT, candidates TEXT NOT NULL, "
                       "PRIMARY KEY (kind, py)) WITHOUT ROWID")
            for kind, source in enumerate(sources):
                with source.open(encoding="utf-8") as f:
                    entries = json.load(f)
                if not isinstance(entries, dict) or not entries:
                    raise ValueError(f"无效的拼音词库 {source.name}")
                db.executemany("INSERT INTO entries VALUES (?, ?, ?)", (
                    (kind, py, json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
                    for py, rows in entries.items()
                ))
                counts.append(len(entries))
                del entries
            if signature != _signature(sources):
                raise RuntimeError("构建期间词库有变化，请重试")
            db.execute("INSERT INTO metadata VALUES (?)", (signature,))
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("拼音索引校验失败")
        os.replace(tmp, INDEX_PATH)
    finally:
        tmp.unlink(missing_ok=True)
    return counts


class IndexedDagParams(DefaultDagParams):
    """Retain Pinyin2Hanzi's DAG and scoring, replacing only key lookup."""
    def __init__(self):
        if sqlite3 is None or not INDEX_PATH.is_file():
            raise FileNotFoundError("没有可用的拼音索引")
        sources = _sources()
        if INDEX_PATH.stat().st_mtime_ns < max(path.stat().st_mtime_ns for path in sources):
            raise ValueError("拼音索引已过期")
        # Every rebuild replaces the entire file. No writer changes it in place.
        db = sqlite3.connect(INDEX_PATH.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            db.execute("PRAGMA cache_size=-512")
            if db.execute("SELECT signature FROM metadata").fetchone() != (_signature(sources),):
                raise ValueError("拼音索引版本或数据源已变更")
        except Exception:
            db.close()
            raise
        self._db = db
        self._fallback = None

    def get_phrase(self, pinyin_list, num=6):
        if not pinyin_list:
            return []
        if self._fallback is None:
            try:
                row = self._db.execute(
                    "SELECT candidates FROM entries WHERE kind=? AND py=?",
                    (0 if len(pinyin_list) == 1 else 1, ",".join(pinyin_list)),
                ).fetchone()
                if row is None:
                    return []
                candidates = json.loads(row[0])
                if not isinstance(candidates, list):
                    raise ValueError("无效的候选词条")
                return candidates[:num]
            except (sqlite3.Error, ValueError, TypeError):
                # A read error can first surface on a rarely accessed page.
                self._db.close()
                self._fallback = DefaultDagParams()
        return self._fallback.get_phrase(pinyin_list, num)


def _get_params():
    global _dag_params
    if _dag_params is None:
        try:
            _dag_params = IndexedDagParams()
        except Exception:
            _dag_params = DefaultDagParams()
    return _dag_params

def segment_pinyin(raw: str):
    s = raw.lower().replace("'", "").strip()
    if not s:
        return []
    res = []
    i = 0
    n = len(s)
    while i < n:
        matched = None
        # Greedy longest valid syllable match (max length 6, e.g., zhuang)
        for L in range(min(6, n - i), 0, -1):
            sub = s[i:i+L]
            if sub in _SYLLABLE_SET or is_pinyin(sub):
                matched = simplify_pinyin(sub)
                i += L
                break
        if matched:
            res.append(matched)
        else:
            # Try prefix completion for trailing partial syllable (e.g., "zh" -> "zhi", "zhong")
            rem = s[i:]
            pref = next((syl for syl in _ALL_SYLLABLES if syl.startswith(rem)), None)
            if pref:
                res.append(simplify_pinyin(pref))
            break
    return res

def get_candidates(pinyin_buf: str, limit: int = 6):
    if not pinyin_buf:
        return []
    global _rime
    if _rime is None:
        # This runs in the desktop's separate --ime-worker, not the UI loop.
        from rime_engine import Rime, installed
        if installed():
            import atexit
            _rime = Rime()
            atexit.register(_rime.close)
        else:
            _rime = False
    if _rime:
        words = _rime.lookup(pinyin_buf)
        if words:
            return words[:limit]
    syls = segment_pinyin(pinyin_buf)
    if not syls:
        return []
    try:
        params = _get_params()
        items = dag(params, syls, path_num=limit)
        out = []
        seen = set()
        for r in items:
            w = "".join(r.path)
            if w and w not in seen:
                seen.add(w)
                out.append(w)
        # Also include single-char candidates for the first syllable if multi-syllable had few results
        if len(out) < limit and len(syls) > 1:
            for r in dag(params, [syls[0]], path_num=limit):
                w = "".join(r.path)
                if w and w not in seen:
                    seen.add(w)
                    out.append(w)
                    if len(out) >= limit:
                        break
        return out[:limit]
    except Exception:
        return []


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="为离线拼音生成按需读取的 SQLite 索引")
    parser.add_argument("--build-index", action="store_true", required=True)
    parser.parse_args()
    chars, phrases = build_index()
    print(f"{INDEX_PATH.name} · {chars} 个单音键 · {phrases} 个词组键 · {INDEX_PATH.stat().st_size / 1048576:.1f} MiB")
