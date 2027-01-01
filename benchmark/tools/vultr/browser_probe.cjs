"use strict";

const fs = require("node:fs");

const resources = new Set(["stylesheet", "script", "image", "font", "fetch", "xhr", "manifest"]);

function endpoint(side) {
    if (side !== "ce" && side !== "forge") throw new Error("invalid_side");
    return "http://127.0.0.1:" + (side === "ce" ? 8080 : 18450) + "/users/sign_in";
}

function isolation(host) {
    const interfaces = host.readdirSync("/sys/class/net");
    const netns = host.statSync("/proc/self/ns/net").ino;
    if (interfaces.length !== 1 || interfaces[0] !== "lo" || !Number.isSafeInteger(netns) || netns <= 0) {
        throw new Error("invalid_namespace");
    }
    return { netns, loopback: true };
}

function recordBlock(state, category) {
    if (state.blocked === 0) state.first_block = category;
    state.blocked++;
}

function rejectedCategory(request, url, target) {
    const sameOrigin = url.origin === new URL(target).origin;
    const method = request.method();
    if (url.pathname === "/-/collect_events" && (method === "POST" || method === "OPTIONS") &&
        (sameOrigin || url.origin === "http://127.0.0.1:3457") && !url.username && !url.password) {
        return "usage_events";
    }
    if (!sameOrigin) return "origin";
    if (method !== "GET") return "method";
    if (url.username || url.password) return "credentials";
    if (request.isNavigationRequest()) return "navigation";
    if (request.resourceType() !== "other") return "other";

    const path = url.pathname;
    if (path.startsWith("/assets/")) {
        if (path.endsWith(".svg")) return "asset_svg";
        if (path.endsWith(".ico")) return "asset_icon";
        return "asset_other";
    }
    if (path === "/manifest.json" || path === "/-/manifest.json" || path === "/manifest.webmanifest") return "manifest";
    if (path === "/favicon.ico") return "favicon";
    return "other";
}

async function intercept(route, target, state) {
    const request = route.request();
    const url = new URL(request.url());
    const document = request.isNavigationRequest();
    const type = request.resourceType();
    const sprite = type === "other" && /^\/assets\/(?:[\w-]+\/)*[\w-]+\.svg$/.test(url.pathname);
    const allowed = document
        ? !state.opened && type === "document" && url.href === target
        : url.origin === new URL(target).origin && (resources.has(type) || sprite);
    if (!allowed || request.method() !== "GET" || url.username || url.password) {
        recordBlock(state, rejectedCategory(request, url, target));
        return route.abort();
    }
    if (document) state.opened = true;

    // Browser routing may only see the first hop. Inspect the response before Chromium can follow it.
    const response = await route.fetch({ maxRedirects: 0, timeout: 15000 });
    try {
        const status = response.status();
        if ([301, 302, 303, 307, 308].includes(status)) {
            recordBlock(state, document ? "redirect_document" : type === "other" ? "redirect_other" : "redirect_asset");
            if (document) state.redirect = status;
            await route.abort();
        } else {
            await route.fulfill({ response });
        }
    } finally {
        await response.dispose();
    }
}

async function observe(page, target) {
    const login = page.locator('body[data-testid="login-page"]:visible');
    const form = page.locator('form[data-testid="sign-in-form"]:visible');
    const username = form.locator('input[data-testid="username-field"][autocomplete="username"][required]:enabled:not([readonly]):visible');
    const submit = form.locator('button[data-testid="sign-in-button"][type="submit"]:visible');
    const controls = [login, form, username, submit];
    await Promise.all(controls.map(async control => {
        try {
            await control.first().waitFor({ state: "visible", timeout: 10000 });
        } catch (error) {
            if (error.name !== "TimeoutError") throw error;
        }
    }));
    const counts = await Promise.all(controls.map(control => control.count()));
    const single = counts[1] === 1;
    return {
        route: page.url() === target,
        login: counts[0] === 1,
        form: single && await form.evaluate((node, url) =>
            node.hasAttribute("action") && node.method === "post" && node.action === url, target),
        username: single && counts[2] === 1,
        submit: single && counts[3] === 1,
    };
}

async function navigate(page, target, state) {
    let response;
    try {
        response = await page.goto(target, { waitUntil: "domcontentloaded", timeout: 30000 });
    } catch (error) {
        if (!state.redirect) throw error;
        return { status: state.redirect, route: false, login: false, form: false,
            username: false, submit: false };
    }
    const status = response?.status();
    if (!Number.isInteger(status) || status < 100 || status > 599) throw new Error("invalid_status");
    return { status, ...await observe(page, target) };
}

async function probe(browser, target) {
    const context = await browser.newContext({
        viewport: { width: 1280, height: 720 }, locale: "en-US", javaScriptEnabled: true, serviceWorkers: "block",
    });
    const state = { blocked: 0, first_block: "none" };
    let failRoute;
    const failure = new Promise((_, reject) => {
        failRoute = () => reject(new Error("route_failed"));
    });
    try {
        await context.routeWebSocket("**/*", async socket => {
            recordBlock(state, "other");
            await socket.close().catch(failRoute);
        });
        await context.route("**/*", route => intercept(route, target, state).catch(failRoute));
        const page = await context.newPage();
        const result = await Promise.race([navigate(page, target, state), failure]);
        return { ...result, blocked: state.blocked, first_block: state.first_block };
    } finally {
        await context.close();
    }
}

async function main() {
    if (process.argv.length !== 3) throw new Error("invalid_arguments");
    const target = endpoint(process.argv[2]);
    const namespace = isolation(fs);
    const playwright = require("./playwright-core/package.json").version;
    if (playwright !== "1.66.1") throw new Error("invalid_version");
    const { chromium } = require("./playwright-core");
    const browser = await chromium.launch({ headless: true, timeout: 15000 });
    try {
        const version = browser.version();
        if (!/^\d+\.\d+\.\d+\.\d+$/.test(version)) throw new Error("invalid_version");
        return { ...namespace, tool: { playwright, chromium: version }, ...await probe(browser, target) };
    } finally {
        await browser.close();
    }
}

module.exports = { endpoint, isolation, intercept, observe, probe };

if (require.main === module) {
    main().then(result => console.log(JSON.stringify(result))).catch(() => {
        console.error("browser_probe_failed");
        process.exitCode = 2;
    });
}
