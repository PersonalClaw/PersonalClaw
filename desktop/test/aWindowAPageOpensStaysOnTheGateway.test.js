"use strict";
// @tier quick

/**
 * A window a page opens keeps to that page's two rules (`guardPage` in `systemBrowser.js`): a window
 * opens in the app only on the gateway, and nothing in it leaves the gateway; any other web page
 * opens in the system browser. So does every window that one opens in turn.
 *
 * Electron is a stand-in here: `Page` is a page's web contents as far as the rules use them. A window
 * is made as Electron makes it: when the opener's handler allows it, or when the opener has none; and
 * with what the page asked for in `window.open`, then what the handler says on top.
 */

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");

const { guardPage } = require("../systemBrowser");
const { stripComments } = require("./helpers/sandboxedPreload");

const SHELL = path.join(__dirname, "..");
const GATEWAY = "http://127.0.0.1:7777";
const ELSEWHERE = "https://elsewhere.example/page";
const LOADING = "file:///Applications/PersonalClaw.app/Contents/Resources/loading.html";

class Page extends EventEmitter {
  setWindowOpenHandler(handler) {
    this.handler = handler;
  }

  /** The page asks for a window at `url`, made as `asked`. The window's page, or null when none was
   *  made. */
  opens(url, asked = {}) {
    const answer = this.handler ? this.handler({ url }) : { action: "allow" };
    if (answer.action !== "allow") return null;
    const page = new Page();
    page.madeWith = { ...asked, ...answer.overrideBrowserWindowOptions?.webPreferences };
    this.emit("did-create-window", { webContents: page }, { url });
    return page;
  }

  /** Whether the page gets to `url`, by a link or a script, or by a server's redirect. */
  getsTo(url, by = "will-navigate") {
    let stopped = false;
    this.emit(by, { preventDefault: () => (stopped = true) }, url);
    return !stopped;
  }
}

/** The app's page with the rules on it, what the system browser was handed, and a way to switch the
 *  gateway. */
function appPage() {
  let gateway = GATEWAY;
  const handed = [];
  const page = new Page();
  const systemBrowser = {
    open: async (url) => {
      handed.push(url);
      return { ok: true };
    },
  };
  guardPage(page, { allowedOrigin: () => gateway, systemBrowser });
  return { page, handed, switchTo: (origin) => (gateway = origin) };
}

/** A window `page` opened on the gateway. */
function windowOf(page, asked) {
  const opened = page.opens(`${GATEWAY}/a-page`, asked);
  assert.ok(opened, "a window on the gateway opens in the app");
  return opened;
}

/** The two windows every rule is asked of: one the app's page opened, and one that one opened. */
const WINDOWS = [
  ["a window the page opened", (page) => windowOf(page)],
  ["a window that window opened", (page) => windowOf(windowOf(page))],
];

for (const [which, openedFrom] of WINDOWS) {
  describe(`${which} stays on the gateway`, () => {
    it("a link or a script in it that goes to another address opens in the system browser", () => {
      const { page, handed } = appPage();
      assert.equal(openedFrom(page).getsTo(ELSEWHERE), false);
      assert.deepEqual(handed, [ELSEWHERE]);
    });

    it("a server's answer that sends it to another address is stopped the same way", () => {
      const { page, handed } = appPage();
      assert.equal(openedFrom(page).getsTo(ELSEWHERE, "will-redirect"), false);
      assert.deepEqual(handed, [ELSEWHERE]);
    });

    it("it opens no window at another address, and no blank one", () => {
      const { page, handed } = appPage();
      const opened = openedFrom(page);
      assert.equal(opened.opens(ELSEWHERE), null);
      assert.deepEqual(handed, [ELSEWHERE]);
      assert.equal(opened.opens("about:blank"), null);
    });

    it("it goes about on the gateway's own address, in the app", () => {
      const { page, handed } = appPage();
      const opened = openedFrom(page);
      assert.equal(opened.getsTo(`${GATEWAY}/another-page`), true);
      assert.equal(opened.getsTo(`${GATEWAY}/another-page`, "will-redirect"), true);
      assert.ok(opened.opens(`blob:${GATEWAY}/5f0c`), "a page of the gateway's own making");
      assert.deepEqual(handed, []);
    });

    it("the gateway is asked for each time: after a switch, the one before is another address", () => {
      const { page, handed, switchTo } = appPage();
      const opened = openedFrom(page);
      switchTo("https://claw.example.net");
      assert.equal(opened.getsTo("https://claw.example.net/a-page"), true);
      assert.equal(opened.getsTo(`${GATEWAY}/a-page`), false);
      assert.equal(opened.opens(`${GATEWAY}/a-page`), null);
      assert.deepEqual(handed, [`${GATEWAY}/a-page`, `${GATEWAY}/a-page`]);
    });

    it("the shell's own files are not for it", () => {
      const { page } = appPage();
      assert.equal(openedFrom(page).getsTo(LOADING), false);
      assert.equal(openedFrom(page).getsTo("about:blank"), false);
    });
  });
}

describe("how a window a page opens is made", () => {
  const CLOSED = {
    sandbox: true,
    contextIsolation: true,
    nodeIntegration: false,
    nodeIntegrationInSubFrames: false,
    webviewTag: false,
  };

  it("closed, and with no preload", () => {
    const { page } = appPage();
    const opened = windowOf(page);
    assert.deepEqual(opened.madeWith, CLOSED);
    assert.deepEqual(windowOf(opened).madeWith, CLOSED);
  });

  it("whatever the page asked for", () => {
    const asked = Object.fromEntries(Object.entries(CLOSED).map(([name, value]) => [name, !value]));
    assert.deepEqual(windowOf(appPage().page, asked).madeWith, CLOSED);
  });
});

describe("the app's own page", () => {
  it("keeps to the two rules, and its loading page is still let through", () => {
    const { page, handed } = appPage();
    assert.equal(page.getsTo(ELSEWHERE), false);
    assert.equal(page.getsTo(ELSEWHERE, "will-redirect"), false);
    assert.equal(page.opens(ELSEWHERE), null);
    assert.deepEqual(handed, [ELSEWHERE, ELSEWHERE, ELSEWHERE]);
    assert.equal(page.getsTo(`${GATEWAY}/another-page`), true);
    assert.equal(page.getsTo(LOADING), true);
  });
});

describe("every place in the shell that lets a page open a window", () => {
  it("is guardPage: any other answer to a page is a plain no", () => {
    const answers = [];
    for (const name of fs.readdirSync(SHELL).filter((file) => file.endsWith(".js"))) {
      const source = stripComments(fs.readFileSync(path.join(SHELL, name), "utf8"));
      for (const found of source.matchAll(/\.setWindowOpenHandler\((.*)$/gm)) answers.push(`${name}: ${found[1]}`);
    }
    // The second is guardPage's own; `systemBrowser.test.js` holds the app's view to it.
    assert.deepEqual(answers.sort(), [
      'main.js: () => ({ action: "deny" }));',
      "systemBrowser.js: (details) => {",
    ]);
  });
});
