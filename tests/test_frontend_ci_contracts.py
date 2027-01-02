import json
from pathlib import Path
import re
import subprocess
import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"


def _read(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding="utf-8")


def _load_workflow(filename: str) -> dict:
    return yaml.safe_load((WORKFLOWS_DIR / filename).read_text(encoding="utf-8"))


def test_ai_chat_escapes_user_message_before_br():
    html = _read("templates/components/ai_chat.html")
    assert "function escapeHtml(" in html
    for char, entity in [
        ("&", "&amp;"),
        ("<", "&lt;"),
        (">", "&gt;"),
        ('"', "&quot;"),
        ("'", "&#39;"),
    ]:
        assert entity in html, f"missing escape entity {entity} for {char}"
    assert "escapeHtml(content).replace(/\\n/g, '<br>')" in html

    fn_match = re.search(r"function escapeHtml\(text\)\s*\{.*?\n\}", html, re.S)
    assert fn_match is not None
    script = (
        fn_match.group(0)
        + "\nconst input = `<img src=x onerror=\"alert('1')\">&foo\\nbar`;"
        + "\nconst out = escapeHtml(input).replace(/\\n/g, '<br>');"
        + "\nif (out !== '&lt;img src=x onerror=&quot;alert(&#39;1&#39;)&quot;&gt;&amp;foo<br>bar') {"
        + "\n  throw new Error('Unexpected escaped output: ' + out);"
        + "\n}"
    )
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout


def test_place_card_target_blank_has_noopener_noreferrer():
    html = _read("templates/results/place-card.html")
    anchors = re.findall(r"<a\b[^>]*target=[\"']_blank[\"'][^>]*>", html)
    assert anchors, "expected at least one target=_blank link"
    for tag in anchors:
        rel_match = re.search(r'rel=["\']([^"\']+)["\']', tag)
        assert rel_match is not None, f"missing rel attribute in {tag}"
        rel_tokens = set(rel_match.group(1).split())
        assert {"noopener", "noreferrer"}.issubset(rel_tokens)


def test_finder_validates_redirects_and_payment_callback():
    html = _read("public/meetspot_finder.html")

    # S-26: validate result.html_url is root-relative (not protocol-relative or backslash quirk)
    assert 'typeof result.html_url === "string"' in html
    assert 'result.html_url.startsWith("/")' in html
    assert '!result.html_url.startsWith("//")' in html
    assert '!result.html_url.startsWith("/\\\\")' in html

    # S-26: validate checkout_url uses https: inside try/catch
    assert "parsedCheckoutUrl = new URL(data.checkout_url)" in html
    assert 'parsedCheckoutUrl.protocol !== "https:"' in html

    # AP-18: contrast color, timeout handling, encoded checkoutId, capture before replaceState
    submit_hint_match = re.search(r'class="submit-hint".*?>', html, re.S)
    assert submit_hint_match is not None
    assert "#64748b" in submit_hint_match.group(0)
    assert "#94a3b8" not in submit_hint_match.group(0)

    cb_match = re.search(r"async function handlePaymentCallback\(\)\s*\{.*?\n      \}", html, re.S)
    assert cb_match is not None
    cb_body = cb_match.group(0)
    assert cb_body.index('params.get("checkout_id")') < cb_body.index("history.replaceState(")
    assert 'params.delete("payment")' in cb_body
    assert 'params.delete("checkout_id")' in cb_body
    assert "encodeURIComponent(checkoutId)" in cb_body
    assert 'data.status === "timeout"' in cb_body


def test_locales_zh_removes_stale_vercel_wording():
    zh = json.loads(_read("locales/zh.json"))
    msg = zh["api.error.config_error"]
    assert "Vercel" not in msg
    assert "环境变量" in msg


def test_desktop_main_blocks_unsafe_schemes_and_cross_origin_navigation():
    main_js = ROOT / "desktop" / "main.js"
    syntax = subprocess.run(["node", "--check", str(main_js)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    harness = """
const assert = require("assert");
const Module = require("module");
const mainPath = process.argv[1];

let openHandler = null;
let willNavigateHandler = null;
const openedExternal = [];

const fakeElectron = {
  app: {
    setName() {},
    dock: { setIcon() {} },
    whenReady: () => ({ then: (cb) => cb() }),
    on() {},
    quit() {},
  },
  BrowserWindow: class {
    constructor() {
      this.webContents = {
        setWindowOpenHandler: (fn) => { openHandler = fn; },
        on: (event, fn) => {
          if (event === "will-navigate") willNavigateHandler = fn;
        },
      };
    }
    loadURL() {}
    static getAllWindows() { return []; }
  },
  shell: {
    openExternal: (url) => openedExternal.push(url),
  },
};

const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === "electron") return fakeElectron;
  return origLoad.apply(this, arguments);
};

require(mainPath);
assert(typeof openHandler === "function", "missing setWindowOpenHandler");
assert(typeof willNavigateHandler === "function", "missing will-navigate handler");

// setWindowOpenHandler
assert.deepStrictEqual(openHandler({ url: "http://127.0.0.1:8000/result" }), { action: "allow" });
assert.strictEqual(openedExternal.length, 0);

assert.deepStrictEqual(openHandler({ url: "https://example.com/path" }), { action: "deny" });
assert.deepStrictEqual(openedExternal, ["https://example.com/path"]);

assert.deepStrictEqual(openHandler({ url: "http://example.org/" }), { action: "deny" });
assert.deepStrictEqual(openedExternal, ["https://example.com/path", "http://example.org/"]);

for (const bad of ["javascript:alert(1)", "file:///etc/passwd", "not a url"]) {
  const before = openedExternal.length;
  assert.deepStrictEqual(openHandler({ url: bad }), { action: "deny" }, bad);
  assert.strictEqual(openedExternal.length, before, "should not open " + bad);
}

// will-navigate
function nav(url) {
  let prevented = false;
  const before = openedExternal.length;
  willNavigateHandler({ preventDefault: () => { prevented = true; } }, url);
  return { prevented, opened: openedExternal.slice(before) };
}

assert.deepStrictEqual(nav("http://127.0.0.1:8000/zh/"), { prevented: false, opened: [] });
assert.deepStrictEqual(nav("https://example.com/docs"), { prevented: true, opened: ["https://example.com/docs"] });
assert.deepStrictEqual(nav("http://example.net/"), { prevented: true, opened: ["http://example.net/"] });
for (const bad of ["javascript:alert(1)", "file:///etc/passwd", "://broken"]) {
  assert.deepStrictEqual(nav(bad), { prevented: true, opened: [] }, bad);
}
"""
    res = subprocess.run(["node", "-e", harness, str(main_js)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout


def test_all_workflows_valid_yaml_and_no_inline_expression_injection():
    expected = [
        "auto-merge-clean.yml",
        "postmortem-update.yml",
        "postmortem-check.yml",
        "ci.yml",
        "keep-alive.yml",
        "lighthouse-ci.yml",
    ]
    for name in expected:
        wf = _load_workflow(name)
        assert isinstance(wf, dict), name
        jobs = wf.get("jobs", {})
        assert jobs, f"{name} has no jobs"
        for job_name, job in jobs.items():
            for step in job.get("steps", []):
                if "run" in step:
                    assert "${{" not in step["run"], f"{name}:{job_name} has raw expr in run:"
                uses = str(step.get("uses", ""))
                if uses.startswith("actions/github-script"):
                    script = str(step.get("with", {}).get("script", ""))
                    assert "${{" not in script, f"{name}:{job_name} has raw expr in github-script"


def test_auto_merge_workflow_splits_test_and_privileged_merge():
    wf = _load_workflow("auto-merge-clean.yml")
    assert wf["permissions"] == {"contents": "read"}

    test_job = wf["jobs"]["test"]
    merge_job = wf["jobs"]["merge"]
    assert test_job["permissions"] == {"contents": "read"}
    assert "outputs" not in test_job
    assert all(s.get("id") != "pr-type" for s in test_job["steps"])
    test_checkouts = [s for s in test_job["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
    assert len(test_checkouts) == 1
    assert test_checkouts[0]["with"]["persist-credentials"] is False

    assert merge_job["needs"] == "test"
    merge_checkouts = [s for s in merge_job["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
    assert merge_checkouts == []
    assert any(s.get("id") == "pr-type" for s in merge_job["steps"])
    merge_raw = json.dumps(merge_job)
    assert "steps.pr-type.outputs.safe-update" in merge_raw
    assert "needs.test.outputs.safe-update" not in merge_raw
    assert merge_job["permissions"] == {
        "contents": "write",
        "pull-requests": "write",
        "issues": "write",
    }


def test_postmortem_update_validates_commit_sha_and_pins_deps():
    raw = (WORKFLOWS_DIR / "postmortem-update.yml").read_text(encoding="utf-8")
    wf = _load_workflow("postmortem-update.yml")
    assert wf["permissions"] == {"contents": "read"}
    assert wf["jobs"]["update-postmortems"]["permissions"] == {"contents": "write"}
    assert "pyyaml==" in raw
    assert "openai==" in raw
    assert "tenacity==" in raw
    assert "^[0-9a-fA-F]{7,40}$" in raw


def test_postmortem_check_and_readonly_workflows_least_privilege():
    wf = _load_workflow("postmortem-check.yml")
    assert wf["permissions"] == {"contents": "read"}

    check_job = wf["jobs"]["postmortem-check"]
    comment_job = wf["jobs"]["comment-pr"]
    assert check_job["permissions"] == {"contents": "read"}
    check_co = [s for s in check_job["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
    assert len(check_co) == 1
    assert check_co[0]["with"]["persist-credentials"] is False

    check_raw = json.dumps(check_job)
    assert "pyyaml==" in check_raw
    assert "^[0-9a-fA-F]{7,40}$" in check_raw

    assert comment_job["needs"] == "postmortem-check"
    assert [s for s in comment_job["steps"] if str(s.get("uses", "")).startswith("actions/checkout")] == []
    comment_raw = json.dumps(comment_job)
    assert "process.env.POSTMORTEM_OUTPUT" in comment_raw
    assert "process.env.BASE_SHA" in comment_raw

    for name in ("ci.yml", "keep-alive.yml", "lighthouse-ci.yml"):
        ro_wf = _load_workflow(name)
        assert ro_wf["permissions"] == {"contents": "read"}, name
        for job in ro_wf["jobs"].values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout"):
                    assert step.get("with", {}).get("persist-credentials") is False, name


def test_dockerignore_and_dockerfile_hardening():
    entries = {
        line.strip()
        for line in _read(".dockerignore").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required in (
        "config/config.toml",
        ".env.*",
        "data/*.db",
        "tests/",
        "docs/",
        "入驻/",
        "logs/",
        "workspace/",
    ):
        assert required in entries, f"missing .dockerignore entry: {required}"

    dockerfile = _read("Dockerfile")
    assert dockerfile.splitlines()[0].strip() == "FROM python:3.12-slim"
    apt_match = re.search(r"apt-get install.*?(?=\n\n|\n#)", dockerfile, re.S)
    assert apt_match is not None
    assert not re.search(r"\bgit\b", apt_match.group(0))
    assert "${PORT:-8000}" in dockerfile


def test_ai_chat_caps_input_and_guards_history():
    html = _read("templates/components/ai_chat.html")
    textarea_match = re.search(r"<textarea\b[^>]*id=\"chatInput\"[^>]*>", html, re.S)
    assert textarea_match is not None
    assert 'maxlength="1000"' in textarea_match.group(0)

    fn_match = re.search(r"async function sendMessage\(\)\s*\{.*?\n\}", html, re.S)
    assert fn_match is not None
    fn_code = fn_match.group(0)
    assert "message.length > 1000" in fn_code
    assert "historyToSend = conversationHistory.slice(-10)" in fn_code
    assert "if (response.ok && data && data.success)" in fn_code
    assert "reply.slice(0, 1000)" in fn_code

    harness = (
        "const assert = require('assert');\n"
        "let isTyping = false;\n"
        "let conversationHistory = [];\n"
        "const messages = [];\n"
        "const fetchCalls = [];\n"
        "const inputEl = { value: '', style: { height: '' } };\n"
        "const document = { getElementById: () => inputEl };\n"
        "function addMessage(content, type) { messages.push({ content, type }); }\n"
        "function showTypingIndicator() {}\n"
        "function hideTypingIndicator() {}\n"
        "let nextResp = null;\n"
        "async function fetch(url, opts) { fetchCalls.push(JSON.parse(opts.body)); return nextResp; }\n"
        + fn_code
        + "\n(async () => {\n"
        "  inputEl.value = 'x'.repeat(1001);\n"
        "  await sendMessage();\n"
        "  assert.strictEqual(fetchCalls.length, 0);\n"
        "  assert.strictEqual(conversationHistory.length, 0);\n"
        "  inputEl.value = 'hello';\n"
        "  nextResp = { ok: true, json: async () => ({ success: true, response: 'a'.repeat(1500) }) };\n"
        "  await sendMessage();\n"
        "  assert.deepStrictEqual(fetchCalls[0].conversation_history, []);\n"
        "  assert.strictEqual(conversationHistory.length, 2);\n"
        "  assert.strictEqual(conversationHistory[0].role, 'user');\n"
        "  assert.strictEqual(conversationHistory[0].content, 'hello');\n"
        "  assert.strictEqual(conversationHistory[1].role, 'assistant');\n"
        "  assert.strictEqual(conversationHistory[1].content.length, 1000);\n"
        "  inputEl.value = 'second';\n"
        "  nextResp = { ok: false, status: 429, json: async () => ({ detail: 'rate limited' }) };\n"
        "  await sendMessage();\n"
        "  assert.strictEqual(fetchCalls[1].conversation_history.length, 2);\n"
        "  assert.strictEqual(conversationHistory.length, 2);\n"
        "  inputEl.value = 'third';\n"
        "  nextResp = { ok: false, status: 500, json: async () => { throw new Error('not json'); } };\n"
        "  await sendMessage();\n"
        "  assert.strictEqual(conversationHistory.length, 2);\n"
        "})().catch((err) => { console.error(err); process.exit(1); });\n"
    )
    res = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout
