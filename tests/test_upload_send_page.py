"""The personal server's send page: what it holds, and what its own script does, run in node against a stubbed page.

The stub drives a clock of its own, so a wait of minutes takes no time and each test names the seconds of every read.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess

import pytest

from evermatter import upload_page, upload_send_page

LIMIT = 50_000_000
TOKEN = upload_page.page_token("0a" * 32)
OTHER = upload_page.page_token("1b" * 32)
WORDS = upload_page.SENTENCES
KEY = "evermatter-upload-page"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page script")

#: Steps: {"open": fragment}, {"pick": {name, size}}, {"send": true}, {"copy": true}. Each runs until nothing waits.
#: Answers, in order: an object is a JSON reply, {"away": answer} one with a server's fault, "lost" a broken connection,
#: "silent" a reply that never comes, "other" a reply that is not the page's, {"then": answer, "open": fragment} a new
#: link that comes meanwhile.
_RUN = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const run = JSON.parse(fs.readFileSync(0, "utf8"));
const seen = {shown: [], asked: [], copied: [], replaced: []};
let clock = 0, count = 0;
const timers = new Map();
const store = new Map(Object.entries(run.stored || {}));
const refuse = () => { throw new Error("no storage here"); };
const element = (extra = {}) => ({hidden: false, disabled: false, value: "", selected: false, textContent: "",
                                  select() { this.selected = true; }, ...extra});
// A browser lets a script only empty a file input.
const chooser = element({files: []});
Object.defineProperty(chooser, "value", {set(text) { if (text === "") this.files = []; }});
const page = {form: element({hidden: true}), file: chooser, picked: element(), send: element(),
              copy: element(), link: element({hidden: true}), out: {}};
Object.defineProperty(page.out, "textContent", {set(text) { this.now = text; if (text) seen.shown.push(text); }});
const listeners = {};
const location = {hash: run.hash || "", pathname: "/upload/send", origin: "https://capture.example"};
const open = (hash) => { location.hash = hash; listeners.hashchange(); };
const answerWith = (next, signal) => {
  if (next === "lost") return Promise.reject(new TypeError("network"));
  if (next === "silent") return new Promise((_, fail) => { signal.onabort = () => fail(new Error("aborted")); });
  if (next === "other") return Promise.resolve({json: async () => { throw new SyntaxError("not JSON"); }});
  if (next.then) { open(next.open); return answerWith(next.then, signal); }
  if (next.away) return Promise.resolve({status: 503, json: async () => next.away});
  return Promise.resolve({status: 200, json: async () => next});
};
const context = {
  location, AbortController, Error, JSON,
  history: {replaceState(_state, _title, path) { seen.replaced.push(path); location.hash = ""; }},
  document: {getElementById: (id) => page[id]},
  sessionStorage: run.no_storage ? {getItem: refuse, setItem: refuse, removeItem: refuse} : {
    getItem: (key) => store.get(key) ?? null, setItem: (key, value) => store.set(key, value),
    removeItem: (key) => store.delete(key)},
  navigator: run.no_clipboard ? {} : {clipboard: {writeText: async (text) => { seen.copied.push(text); }}},
  addEventListener: (name, listener) => { listeners[name] = listener; },
  setTimeout: (done, after) => { timers.set(++count, {at: clock + after, done}); return count; },
  clearTimeout: (id) => timers.delete(id),
  FormData: class { constructor() { this.fields = []; } append(name, value) { this.fields.push([name, value.name ?? value]); } },
  fetch: (path, request) => {
    seen.asked.push({at: clock / 1000, path, method: request.method ?? "GET", headers: request.headers,
                     ...(request.body ? {fields: request.body.fields} : {})});
    if (!run.answers.length) throw new Error("the page asked more often than the test answers");
    return answerWith(run.answers.shift(), request.signal);
  },
};
const settle = async () => {
  for (;;) {
    await new Promise((done) => setImmediate(done));
    if (!timers.size) return;
    const [id, timer] = [...timers].reduce((first, next) => (next[1].at < first[1].at ? next : first));
    timers.delete(id);
    clock = timer.at;
    timer.done();
  }
};
(async () => {
  vm.runInNewContext(run.script, context);
  await settle();
  for (const step of run.steps || []) {
    if (step.open) open(step.open);
    if (step.pick) { page.file.files = [step.pick]; page.file.onchange(); }
    if (step.send) page.form.onsubmit({preventDefault() {}});
    if (step.copy) page.copy.onclick();
    await settle();
  }
  process.stdout.write(JSON.stringify({...seen, out: page.out.now, form: !page.form.hidden, picked: page.picked.textContent,
    ready: !page.send.disabled, copy: page.copy.textContent, link: page.link, store: Object.fromEntries(store),
    left: run.answers.length}));
})();
"""


def _reply(state: str, on: str = "read", **kwargs) -> dict:
    return upload_page.answer(state, on=on, max_bytes=LIMIT, **kwargs).body()


READY, SAVED, UNKNOWN = _reply("ready"), _reply("saved"), _reply("unknown")
ARRIVING, SAVING, ENDED = _reply("arriving"), _reply("saving"), _reply("ended")
PHOTO = {"name": "photo.jpg", "size": 4}


def _script() -> str:
    (script,) = re.findall(r"<script>(.*?)</script>", upload_send_page.render(LIMIT).html, re.DOTALL)
    return script


def _run(answers: list, *, hash: str = "#" + TOKEN, **run) -> dict:
    done = subprocess.run(["node", "-e", _RUN], capture_output=True, text=True, timeout=60,
                          input=json.dumps({"script": _script(), "answers": answers, "hash": hash, **run}))
    assert done.returncode == 0, done.stderr
    page = json.loads(done.stdout)
    assert page["left"] == 0, page
    return page


def _times(page: dict) -> list[float]:
    return [asked["at"] for asked in page["asked"]]


def test_the_page_is_the_same_for_every_link_and_admits_only_its_own_script():
    page = upload_send_page.render(LIMIT)

    assert page is upload_send_page.render(LIMIT)
    assert upload_page.TOKEN_PREFIX not in page.html
    policy = dict(part.split(" ", 1) for part in page.headers["Content-Security-Policy"].split("; "))
    assert policy == {
        "default-src": "'none'", "connect-src": "'self'", "form-action": "'none'", "base-uri": "'none'",
        "frame-ancestors": "'none'",
        **{f"{name}-src": "'sha256-" + base64.b64encode(hashlib.sha256(re.findall(
            rf"<{name}>(.*?)</{name}>", page.html, re.DOTALL)[0].encode()).digest()).decode() + "'"
           for name in ("script", "style")},
    }
    assert page.headers["Referrer-Policy"] == "no-referrer" and page.headers["Cache-Control"] == "no-store"
    assert page.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    # No element loads from an address, and no handler or style stands outside the two blocks that the policy admits.
    assert not re.search(r"\b(?:src|href|action|style|on\w+)=", page.html.split("<script>")[0].split("</style>")[1])


def test_every_sentence_of_the_page_is_the_contracts():
    shown = re.sub(r"<(script|style)>.*?</\1>", "", upload_send_page.render(LIMIT).html, flags=re.DOTALL)
    text = {part.strip() for part in re.split(r"<[^>]*>", shown) if part.strip()}

    assert text == {"Evermatter", *(WORDS[key].replace("'", "&#x27;") for key in (
        "whose", "sensitive", "pick", "send", "no_picker", "copy"))}


@needs_node
def test_the_link_shows_the_form_and_a_send_shows_the_servers_words():
    page = _run([READY, _reply("saved", on="send")], steps=[{"pick": PHOTO}, {"send": True}])

    assert page["shown"] == [READY["text"], WORDS["sending"], SAVED["text"]]
    assert page["picked"] == "photo.jpg" and not page["form"]
    headers = {"Authorization": "Bearer " + TOKEN}
    assert page["asked"] == [
        {"at": 0, "path": "send/status", "method": "GET", "headers": headers},
        {"at": 0, "path": "../upload", "method": "POST", "headers": headers,
         "fields": [["filename", "photo.jpg"], ["file", "photo.jpg"]]},
    ]
    # The address lost the token at once, and the tab keeps it no longer than the upload is open.
    assert page["replaced"] == ["/upload/send"] and page["store"] == {}


@needs_node
def test_nothing_is_sent_before_a_file_is_picked():
    page = _run([READY], steps=[{"send": True}])

    assert page["form"] and not page["ready"] and len(page["asked"]) == 1


@needs_node
def test_a_reload_goes_on_with_the_token_of_the_tab():
    opened = _run([READY])
    assert json.loads(opened["store"][KEY]) == {"token": TOKEN, "sent": False}

    page = _run([READY], hash="", stored=opened["store"])

    assert page["asked"][0]["headers"] == {"Authorization": "Bearer " + TOKEN} and page["form"]


@needs_node
@pytest.mark.parametrize("run", [{"hash": ""}, {"hash": "", "no_storage": True}, {"hash": "", "stored": {KEY: "{"}}],
                         ids=["no-token", "no-storage", "a-broken-entry"])
def test_without_a_token_the_page_asks_for_the_link_again(run):
    page = _run([], **run)

    assert page["shown"] == [WORDS["no_token"]] and not page["form"] and page["asked"] == []


@needs_node
def test_a_browser_without_storage_can_send_until_the_page_is_loaded_again():
    page = _run([READY, _reply("saved", on="send")], no_storage=True, steps=[{"pick": PHOTO}, {"send": True}])

    assert page["out"] == SAVED["text"]


@needs_node
def test_a_new_link_in_the_same_tab_replaces_the_old_one():
    # The old link still waits for its file's end, and its late answer must not stand under the new link.
    page = _run([{"then": SAVED, "open": "#" + OTHER}, READY])

    assert [asked["headers"]["Authorization"] for asked in page["asked"]] == ["Bearer " + TOKEN, "Bearer " + OTHER]
    assert page["out"] == READY["text"] and page["form"]
    assert json.loads(page["store"][KEY]) == {"token": OTHER, "sent": False}


@needs_node
def test_a_new_link_does_not_take_the_file_that_was_chosen_for_the_old_one():
    # Failure caught: the form kept the file, so one press sent it under the new link's title.
    page = _run([READY, READY], steps=[{"pick": PHOTO}, {"copy": True}, {"open": "#" + OTHER}, {"send": True}])

    assert [asked["method"] for asked in page["asked"]] == ["GET", "GET"]
    assert page["form"] and not page["ready"] and page["picked"] == "" and page["copy"] == WORDS["copy"]


@needs_node
def test_the_same_link_again_keeps_the_chosen_file():
    page = _run([READY, READY], steps=[{"pick": PHOTO}, {"open": "#" + TOKEN}])

    assert page["ready"] and page["picked"] == PHOTO["name"]


@needs_node
def test_a_lost_answer_is_read_again_until_the_file_is_settled():
    page = _run([READY, "lost", ARRIVING, SAVING, SAVED], steps=[{"pick": PHOTO}, {"send": True}])

    assert page["shown"] == [READY["text"], WORDS["sending"], UNKNOWN["text"], ARRIVING["text"], SAVING["text"],
                             SAVED["text"]]
    # 2 s and 5 s after the lost answer, and the wait starts again when the last byte has come.
    assert _times(page) == [0, 0, 2, 5, 7]


@needs_node
@pytest.mark.parametrize("lost", ["lost", "other", UNKNOWN], ids=["no-answer", "a-foreign-answer", "unknown"])
def test_an_unknown_end_is_given_up_after_the_contracts_reads(lost):
    page = _run([READY, *[lost] * 6], steps=[{"pick": PHOTO}, {"send": True}])

    assert _times(page) == [0, 0, *upload_page.CONTRACT["times_seconds"]["read_again"]]
    assert page["out"] == WORDS["give_up"] and not page["form"]
    # A later load of the page looks again.
    assert json.loads(page["store"][KEY]) == {"token": TOKEN, "sent": True}


@needs_node
def test_a_long_arrival_is_followed_for_as_long_as_one_send_may_take():
    reads = [0, 2, 5, 10, 20, 40, *range(100, 3600, 60)]

    page = _run([ARRIVING] * len(reads))

    assert _times(page) == reads
    assert page["out"] == WORDS["give_up"]


@needs_node
@pytest.mark.parametrize("lost", ["lost", "other", {"away": UNKNOWN}], ids=["no-answer", "a-foreign-answer", "a-fault"])
def test_before_any_send_the_page_waits_for_a_server_without_an_end(lost):
    page = _run([*[lost] * 30, READY])

    # Nothing was sent, so no sentence asks about a file, and the form comes by itself when a read says so.
    assert page["shown"] == [WORDS["unknown_before_send"]] * 30 + [READY["text"]] and page["form"]
    assert _times(page) == [0, 2, 5, 10, 20, 40, *range(100, 1541, 60)]


@needs_node
def test_an_unknown_file_of_another_tab_is_no_unreachable_server():
    page = _run([*["lost"] * 8, *[UNKNOWN] * 6])

    assert page["shown"] == [*[WORDS["unknown_before_send"]] * 8, *[UNKNOWN["text"]] * 5, WORDS["give_up"]]


@needs_node
def test_a_long_wait_for_a_server_does_not_shorten_the_wait_for_a_file():
    page = _run([*["lost"] * 30, ARRIVING, SAVING, SAVED])

    assert page["shown"][-3:] == [ARRIVING["text"], SAVING["text"], SAVED["text"]]


@needs_node
def test_a_reload_after_a_send_still_asks_what_became_of_the_file():
    page = _run([UNKNOWN, SAVED], hash="", stored={KEY: json.dumps({"token": TOKEN, "sent": True})})

    assert page["shown"] == [UNKNOWN["text"], SAVED["text"]]


@needs_node
def test_a_reply_that_never_comes_counts_as_lost():
    page = _run([READY, "silent", "silent", SAVED], steps=[{"pick": PHOTO}, {"send": True}])

    longest, silent = upload_page.LONGEST_SEND_SECONDS, upload_page.SILENT_SECONDS
    assert _times(page) == [0, 0, longest + 2, longest + 2 + silent + 3]
    assert page["out"] == SAVED["text"]


@needs_node
@pytest.mark.parametrize("refused", [
    _reply("not_saved", on="send", again=True, code=upload_page.UPLOAD_EMPTY, http=400), _reply("busy", on="send"),
    _reply("too_large", on="send"),
], ids=["not_saved", "busy", "too_large"])
def test_a_send_that_kept_nothing_can_be_sent_again(refused):
    page = _run([READY, refused, _reply("saved", on="send")], steps=[{"pick": PHOTO}, {"send": True}, {"send": True}])

    assert page["shown"][2] == refused["text"] and page["out"] == SAVED["text"]
    # Until then the tab keeps the token, for a phone that loads the page again.
    once = _run([READY, refused], steps=[{"pick": PHOTO}, {"send": True}])
    assert json.loads(once["store"][KEY])["token"] == TOKEN


@needs_node
@pytest.mark.parametrize("end", [
    _reply("not_saved", on="send", again=False, code="INVALID_UPLOAD", http=400), _reply("held"),
    _reply("used", on="send"), ENDED, SAVED,
], ids=["not_saved", "held", "used", "ended", "saved"])
def test_an_end_takes_no_other_send_and_keeps_no_token(end):
    page = _run([READY, end], steps=[{"pick": PHOTO}, {"send": True}])

    assert page["out"] == end["text"] and not page["form"] and page["store"] == {}


@needs_node
def test_a_file_over_the_limit_is_refused_without_a_send():
    page = _run([READY], steps=[{"pick": {"name": "film.mp4", "size": LIMIT + 1}}, {"send": True}])

    assert page["out"] == _reply("too_large", on="send")["text"] and page["form"] and len(page["asked"]) == 1
    assert "50 MB" in page["out"]


@needs_node
def test_the_link_can_be_copied_to_another_browser():
    link = "https://capture.example/upload/send#" + TOKEN
    copied = _run([READY], steps=[{"copy": True}])
    assert copied["copied"] == [link] and copied["copy"].startswith(WORDS["copy"]) and copied["link"]["hidden"]

    by_hand = _run([READY], steps=[{"copy": True}], no_clipboard=True)
    assert by_hand["link"]["value"] == link and by_hand["link"]["selected"] and not by_hand["link"]["hidden"]


@needs_node
@pytest.mark.parametrize("fragment", ["%", "no%20token", "t\u00f6ken"])
def test_a_link_that_was_copied_wrongly_hears_the_servers_answer(fragment):
    page = _run([ENDED], hash="#" + fragment)

    assert page["out"] == ENDED["text"] and page["asked"][0]["headers"]["Authorization"].isascii()


@needs_node
def test_an_answer_is_shown_as_text_and_judged_by_its_state():
    odd = {"state": "saved", "text": "<b>Saved.</b>", "again": "no"}
    page = _run([odd])

    assert page["out"] == "<b>Saved.</b>" and not page["form"]
    assert "innerHTML" not in _script()
