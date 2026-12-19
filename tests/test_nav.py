import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JavaScript navigation tests")
def test_label_navigation_tracks_hash_on_desktop_and_mobile():
    nav = Path(__file__).resolve().parents[1] / "web" / "nav.js"
    script = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const listeners = {};
const links = [];
class Element {
  constructor() { this.dataset = {}; this.attributes = {}; this.children = []; this.classList = { add() {} }; }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; }
  appendChild(child) { this.children.push(child); child.parent = this; }
  insertBefore(child) { this.appendChild(child); }
  querySelector() { return null; }
  closest(selector) { return selector === ".app-nav-bottom" && this.parent?.className === "app-nav-bottom" ? this.parent : null; }
}
const mount = new Element();
const header = new Element();
const media = { matches: false, addEventListener(name, fn) { listeners.media = fn; } };
const location = { pathname: "/labels.html", href: "http://localhost/labels.html", search: "", hash: "" };
const document = {
  body: new Element(),
  getElementById(id) { return id === "appNav" ? mount : null; },
  createElement() { const el = new Element(); links.push(el); return el; },
  querySelector(selector) { return selector === ".header-inner" ? header : null; },
  querySelectorAll() { return links.filter(link => link.dataset.appTab); },
};
const window = {
  matchMedia() { return media; },
  addEventListener(name, fn) { listeners[name] = fn; },
};
const source = fs.readFileSync(process.argv[1], "utf8").replace(/^import .*;\s*$/gm, "");
vm.runInNewContext(source, { document, window, location, URL, URLSearchParams });
function selected(nav) {
  return links.filter(link => link.parent?.className === nav && link.attributes["aria-current"] === "page")
              .map(link => link.dataset.appTab);
}
for (const [hash, expected] of [["", "labels"], ["#editor", "labels"], ["#templates", "templates"],
                                ["#TEMPLATES", "templates"], ["#other", "labels"]]) {
  location.hash = hash;
  listeners.hashchange();
  for (const mobile of [false, true]) {
    media.matches = mobile;
    listeners.media();
    assert.deepEqual(selected(mobile ? "app-nav-bottom" : "app-nav-top"), [expected], hash);
  }
}
"""
    subprocess.run(["node", "-e", script, str(nav)], check=True)
