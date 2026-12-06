#!/usr/bin/env python3
"""Build atelier/www/index.html from build/app_template.html + build/seed_empty.json.

Applies the Home Assistant swaps described in HANDOVER.md. Every swap must match
exactly once, so a template change that breaks a swap fails loudly.

    python atelier/build/build.py          # writes www/index.html
    python atelier/build/build.py --check  # exits 1 if www/index.html is stale
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "app_template.html")
SEED = os.path.join(HERE, "seed_empty.json")
OUT = os.path.join(HERE, "..", "www", "index.html")


def swap(s, old, new, label):
    n = s.count(old)
    if n != 1:
        raise SystemExit("swap %r matched %d times (expected 1)" % (label, n))
    return s.replace(old, new)


def swap_block(s, start, end, new, label):
    """Replace from `start` up to and including the first `end` after it."""
    if s.count(start) != 1:
        raise SystemExit("block %r start matched %d times" % (label, s.count(start)))
    i = s.index(start)
    j = s.index(end, i) + len(end)
    return s[:i] + new + s[j:]


SET_STORAGE_UI = (
    "function setStorageUI(){\n"
    "  const dot=document.getElementById('storDot');const lbl=document.getElementById('storLabel');"
    "const btn=document.getElementById('btnConnect');\n"
    "  if(dot)dot.className='dotmini on';if(lbl)lbl.textContent='Home Assistant';"
    "if(btn)btn.style.display='none';\n"
    "}\n"
)

SAVE = (
    "async function save(){\n"
    "  try{localStorage.setItem('atelier-data',JSON.stringify(state));}catch(e){}\n"
    "  haDirty=true;\n"
    "  const dot=document.getElementById('storDot');if(dot)dot.className='dotmini save';\n"
    "  clearTimeout(saveTimer);\n"
    "  saveTimer=setTimeout(haFlush,400);\n"
    "}\n"
)

LOAD_INITIAL = (
    "async function loadInitial(){\n"
    "  try{\n"
    "    const r=await fetch('data',{cache:'no-store'});\n"
    "    if(r.ok){const txt=await r.text();const j=(txt&&txt.trim())?JSON.parse(txt):null;"
    "if(j&&typeof j==='object'){haAdopt(txt);state=migrate(j);return;}}\n"
    "  }catch(e){}\n"
    "  try{const ls=localStorage.getItem('atelier-data');if(ls){state=migrate(JSON.parse(ls));return;}}catch(e){}\n"
    "  state=migrate(deepClone(SEED));\n"
    "}\n"
)


def build():
    with open(TEMPLATE, encoding="utf-8") as f:
        s = f.read()
    with open(SEED, encoding="utf-8") as f:
        seed = f.read().strip()
    s = swap(s, "const SEED = __SEED_JSON__;", "const SEED = %s;" % seed, "seed")
    s = swap_block(s, "function setStorageUI(){", "\n}\n", SET_STORAGE_UI, "setStorageUI")
    s = swap_block(s, "async function save(){", "\n}\n", SAVE, "save")
    s = swap_block(s, "async function loadInitial(){", "\n}\n", LOAD_INITIAL, "loadInitial")
    s = swap_block(s, "function showReconnectPrompt(){", "\n}\n", "function showReconnectPrompt(){}\n",
                   "showReconnectPrompt")
    s = swap(s, "document.title='Side Business Tracker v'+APP_VERSION;",
             "document.title='Atelier (HA) v'+APP_VERSION;", "title")
    # Home Assistant-only features (sync, eMAG panel) are switched on in the HA build.
    s = swap(s, "const HA_BUILD=false;", "const HA_BUILD=true;", "HA_BUILD")
    if "__SEED_JSON__" in s or re.search(r"fileHandle\.createWritable", s):
        raise SystemExit("HA build still contains file-mode code")
    return s


def main():
    out = build()
    if "--check" in sys.argv:
        with open(OUT, encoding="utf-8") as f:
            cur = f.read()
        if cur != out:
            print("www/index.html is stale - run build.py")
            sys.exit(1)
        print("www/index.html is up to date")
        return
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    print("wrote %s (%d bytes)" % (os.path.normpath(OUT), len(out)))


if __name__ == "__main__":
    main()
