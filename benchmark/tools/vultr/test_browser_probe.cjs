const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const test = require("node:test");
const { endpoint, isolation, intercept, observe, probe } = require("./browser_probe.cjs");

const target = "http://127.0.0.1:8080/users/sign_in";

test("the CLI accepts only the two anonymous pages and never echoes parameters", () => {
    assert.equal(endpoint("ce"), target);
    assert.equal(endpoint("forge"), "http://127.0.0.1:18450/users/sign_in");
    for (const arg of ["constructor", "user", "http://example.invalid"]) {
        assert.throws(() => endpoint(arg));
    }
    const result = spawnSync(process.execPath, [require.resolve("./browser_probe.cjs"), "ce", "private"], {
        encoding: "utf8", timeout: 5000,
    });
    assert.equal(result.status, 2);
    assert.equal(result.stdout, "");
    assert.equal(result.stderr, "browser_probe_failed\n");
});

test("verify the namespace inode and every interface before launch", () => {
    function inspect(names, ino) {
        return isolation({
            readdirSync(path) {
                assert.equal(path, "/sys/class/net");
                return names;
            },
            statSync(path) {
                assert.equal(path, "/proc/self/ns/net");
                return { ino };
            },
        });
    }
    assert.deepEqual(inspect(["lo"], 42), { netns: 42, loopback: true });
    assert.throws(() => inspect(["lo", "eth0"], 42));
    assert.throws(() => inspect([], 42));
    assert.throws(() => inspect(["lo"], 0));
});

async function request(state, url, type, method = "GET", status = 200, handler = route => intercept(route, target, state)) {
    const calls = [];
    const response = { status: () => status, dispose() { calls.push("dispose"); } };
    const route = {
        request: () => ({
            url: () => url, method: () => method, resourceType: () => type,
            isNavigationRequest: () => type === "document",
        }),
        fetch(options) {
            assert.equal(options.maxRedirects, 0);
            calls.push("fetch");
            return response;
        },
        fulfill(args) {
            assert.deepEqual(args, { response });
            calls.push("fulfill");
        },
        abort() { calls.push("abort"); },
    };
    await handler(route);
    return calls;
}

test("only the initial document and same-origin assets can reach the lab", async () => {
    const state = { blocked: 0 };
    const served = ["fetch", "fulfill", "dispose"];
    assert.deepEqual(await request(state, target, "document"), served);
    assert.deepEqual(await request(state, new URL("/assets/login.js", target).href, "script"), served);
    const rejected = [
        [target, "document"], [target + "?next", "document"], [target, "fetch", "POST"],
        ["http://127.0.0.1:18450/logo", "image"], ["https://example.invalid/app.js", "script"],
        ["http://name@127.0.0.1:8080/logo", "image"], [target, "eventsource"],
    ];
    for (const args of rejected) assert.deepEqual(await request(state, ...args), ["abort"]);
    assert.equal(state.blocked, rejected.length);
});

test("Chromium's other resource type is limited to same-origin SVG assets", async () => {
    const state = { blocked: 0 };
    const sprite = new URL("/assets/icons-" + "a".repeat(64) + ".svg", target);
    assert.deepEqual(await request(state, sprite.href, "other"), ["fetch", "fulfill", "dispose"]);
    const rejected = [
        [new URL("/private.svg", target).href, "other"],
        [new URL("/assets/client.js", target).href, "other"],
        [new URL(sprite.pathname, endpoint("forge")).href, "other"],
        [sprite.href, "other", "POST"],
    ];
    for (const args of rejected) assert.deepEqual(await request(state, ...args), ["abort"]);
    assert.equal(state.blocked, rejected.length);
});

test("browser never follows document or asset redirects", async () => {
    for (const type of ["document", "script"]) {
        const state = { blocked: 0 };
        assert.deepEqual(await request(state, target, type, "GET", 302), ["fetch", "abort", "dispose"]);
        assert.equal(state.blocked, 1);
        if (type === "document") assert.equal(state.redirect, 302);
    }
});

test("a missing or ambiguous UI produces booleans, browser errors propagate", async () => {
    const timeout = Object.assign(new Error(), { name: "TimeoutError" });
    for (const count of [0, 2]) {
        const locator = {
            first() { return this; },
            waitFor: async () => { throw timeout; },
            count: async () => count,
            locator() { return this; },
        };
        const page = { url: () => target, locator: () => locator };
        assert.deepEqual(await observe(page, target), {
            route: true, login: false, form: false, username: false, submit: false,
        });
        locator.waitFor = async () => { throw new Error("browser closed"); };
        await assert.rejects(observe(page, target), /browser closed/);
    }
});

test("an aborted redirect reports its original status without rendering the destination", async () => {
    let handler;
    let closed = false;
    const context = {
        routeWebSocket() {},
        route(pattern, callback) { handler = callback; },
        newPage: () => ({
            async goto(url) {
                await request({}, url, "document", "GET", 307, handler);
                throw new Error("navigation aborted");
            },
        }),
        close() { closed = true; },
    };
    const browser = { newContext(options) {
        assert.deepEqual(options, {
            viewport: { width: 1280, height: 720 }, locale: "en-US", javaScriptEnabled: true, serviceWorkers: "block",
        });
        return context;
    } };
    assert.deepEqual(await probe(browser, target), {
        status: 307, route: false, login: false, form: false, username: false, submit: false, blocked: 1,
    });
    assert.equal(closed, true);
});

test("an asynchronous asset failure stops the probe and closes the context", async () => {
    let handler;
    let closed = false;
    const context = {
        routeWebSocket() {},
        route(pattern, callback) { handler = callback; },
        newPage: () => ({
            async goto() {
                await handler({ request() { throw new Error("unexpected network error"); } });
                return null;
            },
        }),
        close() { closed = true; },
    };
    await assert.rejects(probe({ newContext: () => context }, target), /route_failed/);
    assert.equal(closed, true);
});
