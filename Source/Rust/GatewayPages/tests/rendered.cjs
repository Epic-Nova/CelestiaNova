// node rendered.cjs 503.html vpn.html [screenshot-dir]
// Inputs are the two HTML response bodies emitted by the Rust gateway.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const [unavailable, vpn, shots] = process.argv.slice(2);
assert(unavailable && vpn && process.argv.length <= 5, "Usage: node rendered.cjs 503.html vpn.html [screenshot-dir]");
if (shots) fs.mkdirSync(shots, { recursive: true });
const csp = "default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";
const longHost = ["a".repeat(63), "b".repeat(63), "c".repeat(63), "d".repeat(56), "test"].join(".");

async function checkWidth(page, label) {
    const overflow = await page.evaluate(() => {
        const width = document.documentElement.clientWidth;
        return [...document.querySelectorAll("html,body,main,dd,h1,p,a,label")].flatMap(element => {
            const box = element.getBoundingClientRect();
            if (box.width && (box.left < -1 || box.right > width + 1 ||
                (element.clientWidth && element.scrollWidth > element.clientWidth + 1))) {
                return [element.tagName + " " + element.scrollWidth + "/" + element.clientWidth];
            }
            return [];
        });
    });
    assert.deepEqual(overflow, [], label + " horizontal overflow");
}

async function checkMotion(page, label) {
    const moving = await page.evaluate(async () => {
        const elements = [...document.querySelectorAll(".flow, .flow *")];
        const position = () => elements.flatMap(element => [null, "::before", "::after"].map(pseudo => {
            const style = getComputedStyle(element, pseudo);
            return [style.transform, style.translate, style.backgroundPosition].join("|");
        })).join(";");
        const initial = position();
        const end = performance.now() + 3000;
        while (performance.now() < end) {
            await new Promise(requestAnimationFrame);
            if (position() !== initial) return true;
        }
        return false;
    });
    assert(moving, label + " expected visible movement on .flow");
}

async function checkStopped(page, label) {
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const running = await page.evaluate(() => document.getAnimations()
        .filter(a => a.playState === "running").map(a => a.animationName || a.id));
    assert.deepEqual(running, [], label + " animations still running");
}

async function render(browser, name, file, status, width) {
    const label = name + " " + width + "px";
    const url = "https://gateway.example.test/" + name;
    const body = fs.readFileSync(file);
    const context = await browser.newContext({
        viewport: { width, height: width === 320 ? 640 : 900 },
        reducedMotion: "no-preference",
        serviceWorkers: "block",
    });
    const requests = [];
    try {
        // No network access, even if a future template accidentally embeds a remote asset.
        await context.route("**/*", route => {
            const req = route.request();
            requests.push(req.url());
            if (requests.length !== 1 || req.url() !== url || !req.isNavigationRequest()) return route.abort();
            return route.fulfill({ status, body, contentType: "text/html; charset=utf-8",
                headers: { "Content-Security-Policy": csp } });
        });
        const page = await context.newPage();
        page.setDefaultTimeout(5000);
        await page.addInitScript(() => {
            window.violations = [];
            document.addEventListener("securitypolicyviolation", e => window.violations.push([e.violatedDirective, e.blockedURI]));
        });
        const response = await page.goto(url);
        assert.equal(response.status(), status, label);
        const fonts = await page.evaluate(async () => {
            await document.fonts.ready;
            return [...document.fonts].filter(font => font.status === "loaded")
                .map(font => font.family.replace(/["']/g, "") + " " + font.weight);
        });
        for (const face of ["Barlow Condensed 700", "Plus Jakarta Sans 500"]) {
            assert(fonts.includes(face), label + " missing loaded face " + face + " in " + JSON.stringify(fonts));
        }
        const links = await page.locator("a[href]").evaluateAll(anchors => anchors
            .filter(a => a.origin !== location.origin).map(a => a.href));
        assert.equal(links.length, name === "vpn" ? 1 : 0, label + " external links");
        if (links.length) assert.equal(new URL(links[0]).protocol, "https:", label + " portal link");
        await checkWidth(page, label);
        await checkMotion(page, label);
        if (shots) await page.screenshot({ path: path.join(shots, name + "-" + width + ".png"), fullPage: true });
        const pause = page.locator("#pause");
        await pause.evaluate(input => input.click());
        assert(await pause.isChecked(), label + " pause control");
        await checkStopped(page, label + " paused");
        await pause.evaluate(input => input.click());
        await checkMotion(page, label + " resumed");
        await page.emulateMedia({ reducedMotion: "reduce" });
        await checkStopped(page, label + " reduced motion");
        await page.locator("dd").first().evaluate((dd, host) => { dd.textContent = host + "/"; }, longHost);
        await checkWidth(page, label + " long host");
        assert.deepEqual(requests, [url], label + " unexpected network request");
        assert.deepEqual(await page.evaluate(() => window.violations), [], label + " CSP violations");
        console.log("PASS", label);
    } finally {
        await context.close();
    }
}

(async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM || "/usr/bin/chromium" });
    try {
        for (const width of [320, 412, 1440]) {
            await render(browser, "503", unavailable, 503, width);
            await render(browser, "vpn", vpn, 403, width);
        }
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
