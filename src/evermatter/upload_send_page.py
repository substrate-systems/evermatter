"""The personal server's page that lets a person send one file by a link.

The page is the same bytes for every link: its token stays in the URL fragment, which no request carries, and travels
only in the authorization header of a send and of a status read. Every sentence it shows is the contract's or the
server's answer (`upload_page`); the script compares states and writes no words of its own. On Cloud the gateway serves
a page that is built from the same contract.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import html
import json
from dataclasses import dataclass

from . import upload_page

# Raw, so a JS escape reaches the browser as written instead of being read by Python. `PAGE` comes before it.
_SCRIPT = r"""
const KEY = "evermatter-upload-page";
const WAITING = ["arriving", "saving", "unknown"];
const NOTHING = {...PAGE.unknown, away: true};
const get = (id) => document.getElementById(id);
const form = get("form"), file = get("file"), picked = get("picked"), send = get("send"), copy = get("copy");
const link = get("link"), out = get("out");

// The token and whether this tab has sent a file, so a phone that unloads the page while its camera is open goes on.
// A browser without storage works until the page is loaded again.
let token = "", sent = false, turn = 0;
try { ({token = "", sent = false} = JSON.parse(sessionStorage.getItem(KEY)) || {}); } catch {}
const keep = () => { try { sessionStorage.setItem(KEY, JSON.stringify({token, sent})); } catch {} };
const forget = () => { token = ""; try { sessionStorage.removeItem(KEY); } catch {} };

const show = (text, again = false) => { out.textContent = text; form.hidden = !again; };
const wait = (seconds) => new Promise((done) => setTimeout(done, seconds * 1000));

// One request with the token. No answer, or one that is not the page's own, says nothing about the file, and neither does
// an `unknown` that comes with a server's fault: `away` tells these apart from an `unknown` about a file that was sent.
const ask = async (path, seconds, request = {}) => {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), seconds * 1000);
  try {
    const headers = {Authorization: "Bearer " + token.replace(/[^!-~]/g, "?")};
    const reply = await fetch(path, {...request, headers, signal: stop.signal});
    const answer = await reply.json();
    if (typeof answer.state !== "string" || typeof answer.text !== "string") return NOTHING;
    return {...answer, away: answer.state === "unknown" && reply.status >= 500};
  } catch {
    return NOTHING;
  } finally {
    clearTimeout(timer);
  }
};
const read = () => ask("send/status", PAGE.silent);

// Shows an answer, and reads again while it may still change: soon at first, then rarely while the file arrives. Before
// any send it waits for a server without an end, since there is no file to speak of.
const follow = async (answer, mine) => {
  let total = 0, since = 0, before = "", idle = false;
  while (mine === turn) {
    if (!WAITING.includes(answer.state)) {
      if (answer.again !== true) forget();
      return show(answer.text, answer.again === true);
    }
    const left = idle;
    idle = answer.away === true && !sent;
    if (left && !idle) total = since = 0;
    // The last byte starts the save, which gets the short waits for itself.
    if (before === "arriving" && answer.state !== "arriving") since = 0;
    before = answer.state;
    const rarely = idle ? PAGE.idle : before === "arriving" ? PAGE.arriving : Infinity;
    const next = PAGE.again.find((at) => at > since) ?? since + rarely;
    if (!idle && total + next - since > PAGE.longest) return show(PAGE.words.give_up);
    show(idle ? PAGE.words.unknown_before_send : answer.text);
    await wait(next - since);
    total += next - since;
    since = next;
    if (mine === turn) answer = await read();
  }
};

const begin = async () => {
  let given = location.hash.slice(1);
  try { given = decodeURIComponent(given); } catch {}
  if (given) {
    history.replaceState(null, "", location.pathname);
    if (given !== token) {
      // Another link begins again: the file that was chosen for the earlier one must not go with this one.
      token = given;
      sent = false;
      file.value = "";
      file.onchange();
      copy.textContent = PAGE.words.copy;
    }
    keep();
  }
  const mine = ++turn;
  link.hidden = true;
  if (!token) return show(PAGE.words.no_token);
  show("");
  const answer = await read();
  await follow(answer, mine);
};

file.onchange = () => { picked.textContent = file.files[0] ? file.files[0].name : ""; send.disabled = !file.files[0]; };

copy.onclick = async () => {
  link.value = location.origin + location.pathname + "#" + token;
  try {
    await navigator.clipboard.writeText(link.value);
    copy.textContent = PAGE.words.copy + " \u2713";
  } catch {
    // No clipboard here: the person copies it by hand.
    link.hidden = false;
    link.select();
  }
};

form.onsubmit = async (event) => {
  event.preventDefault();
  const chosen = file.files[0];
  if (!chosen) return;
  if (chosen.size > PAGE.max_bytes) return show(PAGE.too_large, true);
  const mine = ++turn;
  const body = new FormData();
  body.append("filename", chosen.name);
  body.append("file", chosen, chosen.name);
  sent = true;
  keep();
  show(PAGE.words.sending);
  const answer = await ask("../upload", PAGE.longest, {method: "POST", body});
  await follow(answer, mine);
};

addEventListener("hashchange", begin);
file.onchange();
begin();
"""

_STYLE = """
:root{color-scheme:light dark}
body{font:1rem/1.5 system-ui,sans-serif;max-width:30rem;margin:0 auto;padding:1.5rem 1rem}
h1{font-size:1.25rem;margin:0 0 1rem}
p{margin:0 0 1rem;overflow-wrap:anywhere}
input,button,.pick{box-sizing:border-box;font:inherit;width:100%;min-height:3rem;padding:.6rem 1rem;border-radius:.5rem}
.pick{display:block;text-align:center;cursor:pointer;border:1px solid}
button{border:1px solid;background:none;color:inherit;cursor:pointer}
#send{background:CanvasText;color:Canvas;border-color:CanvasText;margin-bottom:2rem}
#send:disabled{opacity:.45;cursor:default}
#file{position:absolute;width:1px;min-height:1px;height:1px;padding:0;opacity:0}
#file:focus-visible+.pick,button:focus-visible{outline:3px solid Highlight;outline-offset:2px}
#picked{min-height:1.5rem;margin:.5rem 0 1rem}
#link{margin-top:.5rem;border:1px solid}
[hidden]{display:none!important}
"""


@dataclass(frozen=True)
class SendPage:
    """The page and the headers that it is served with."""

    html: str
    headers: dict[str, str]


def _source(text: str) -> str:
    """The content-security-policy source that admits exactly this inline text."""
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def _script(max_bytes: int) -> str:
    """The script with the contract's sentences and times, and this server's limit."""
    times = upload_page.CONTRACT["times_seconds"]
    page = {
        "words": dict(upload_page.SENTENCES),
        "unknown": upload_page.answer("unknown", on="read").body(),
        "too_large": upload_page.answer("too_large", on="send", max_bytes=max_bytes).text,
        "max_bytes": max_bytes,
        "again": times["read_again"],
        "arriving": times["read_again_while_arriving"],
        "idle": times["read_again_without_an_answer"],
        "longest": upload_page.LONGEST_SEND_SECONDS,
        "silent": upload_page.SILENT_SECONDS,
    }
    # No `<` can end the script element early, whatever a sentence of the contract says one day.
    return "\nconst PAGE = " + json.dumps(page).replace("<", "\\u003c") + ";" + _SCRIPT


@functools.lru_cache(maxsize=2)
def render(max_bytes: int) -> SendPage:
    """The page for a server that takes files up to `max_bytes`: equal bytes for every link."""
    script = _script(max_bytes)
    words = {key: html.escape(text) for key, text in upload_page.SENTENCES.items()}
    return SendPage(
        html=f"""<!doctype html>
<html lang=en>
<meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Evermatter</title>
<style>{_STYLE}</style>
<h1>Evermatter</h1>
<p id=out role=status></p>
<form id=form hidden>
<p>{words["whose"]}</p>
<p>{words["sensitive"]}</p>
<input id=file type=file><label class=pick for=file>{words["pick"]}</label>
<p id=picked></p>
<button id=send type=submit>{words["send"]}</button>
<p>{words["no_picker"]}</p>
<button id=copy type=button>{words["copy"]}</button>
<input id=link readonly hidden aria-label="{words["copy"]}">
</form>
<script>{script}</script>
</html>""",
        # The page runs only its own script and talks only to this server; nothing caches it, passes its address on, or
        # keeps a hold on its window from the page that opened it.
        headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src {_source(script)}; style-src {_source(_STYLE)}; connect-src 'self'; "
                "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
            **upload_page.CONTRACT["page_headers"],
        },
    )
