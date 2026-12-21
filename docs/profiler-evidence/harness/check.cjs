const { chromium } = require("playwright"),
  fs = require("fs"),
  { spawn } = require("child_process");
const dir = __dirname,
  phase = process.argv[2],
  out = dir + "/" + phase;
fs.mkdirSync(out, { recursive: true });
(async () => {
  const browser = await chromium.launch();
  for (const n of process.argv[3] ? [+process.argv[3]] : [7, 65, 650, 6500]) {
    const child = spawn(
      process.env.PYTHON,
      [
        "-c",
        `
from tokenscope.webdash import Server
import threading,psutil,sys
s=Server(sys.argv[1],now=lambda:1797856800)
p=psutil.Process()
threading.Thread(target=s.serve_forever,daemon=True).start()
print(s.url(days=7),flush=True)
for line in sys.stdin:
 m=p.memory_info()
 print(round(m.rss/1e6),round(getattr(m,'peak_wset',0)/1e6),round(sum(p.cpu_times()[:2]),3),flush=True)
`,
        dir + "/" + n,
      ],
      { stdio: ["pipe", "pipe", "inherit"] },
    );
    const read = () =>
      new Promise((r) =>
        child.stdout.once("data", (v) => r(v.toString().trim())),
      );
    const url = await read(),
      p = await browser.newPage({ viewport: { width: 1440, height: 960 } });
    p.on("pageerror", (e) => console.error(e.message));
    await p.addInitScript(() => {
      window.times = {};
      new MutationObserver(() => {
        for (const id of ["head", "trend", "sessions"])
          if (
            !times[id] &&
            document.querySelector(
              "#sec-" +
                id +
                ":not([aria-busy=true]) ." +
                { head: "stat", trend: "chart", sessions: "tbl" }[id],
            )
          )
            times[id] = performance.now();
        if (!times.draw && document.querySelector("#sec-trend svg"))
          times.draw = performance.now();
        if (
          !times.done &&
          document.querySelector(".stat") &&
          !document.querySelector("[aria-busy=true]")
        )
          times.done = performance.now();
      }).observe(document, {
        childList: true,
        attributes: true,
        subtree: true,
      });
    });
    for (let i = 0; i < 4; i++) {
      await p.goto(url);
      await p.waitForFunction(() => times.done, null, { timeout: 120000 });
      if (!i)
        console.log(
          "frames",
          n,
          await p.evaluate(async () => {
            const start = performance.now(),
              gaps = [];
            let last = start;
            const region = document.querySelector("#sec-sessions");
            region.scrollIntoView();
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
            const jump = performance.now() - start;
            for (let j = 0; j < 20; j++) {
              scrollBy(0, 10);
              await new Promise(requestAnimationFrame);
              const t = performance.now();
              if (j) gaps.push(t - last);
              last = t;
            }
            scrollTo(0, 0);
            return [jump, Math.max(...gaps)];
          }),
        );
      const mem = read();
      child.stdin.write("m\n");
      console.log(
        n,
        i,
        await p.evaluate(() => JSON.stringify(times)),
        await mem,
      );
    }
    for (const theme of ["light", "dark"]) {
      if (n !== 65) break;
      await p.evaluate(() => scrollTo(0, 0));
      await p.emulateMedia({ colorScheme: theme });
      await p.waitForTimeout(220);
      await p.screenshot({
        path: out + "/web-" + theme + ".png",
        fullPage: true,
      });
      if (phase === "after") {
        await p.evaluate(require("axe-core").source);
        console.log(
          theme,
          await p.evaluate(async () =>
            (await axe.run()).violations.map((v) => [
              v.id,
              v.nodes[0].target,
              v.nodes[0].failureSummary.slice(0, 180),
            ]),
          ),
        );
      }
    }
    console.log(
      "filter",
      await p.evaluate(async () => {
        let t = performance.now();
        document.querySelector("#days button").click();
        while (document.querySelector("[aria-busy=true]"))
          await new Promise(requestAnimationFrame);
        return performance.now() - t;
      }),
    );
    if (n === 65 && phase === "after") {
      p.setDefaultTimeout(4000);
      await p.locator(".probe select").selectOption({ index: 1 });
      await p.locator("#sec-trend .hit").nth(3).click();
      if (
        (await p.locator(".probe select").evaluate((s) => s.selectedIndex)) !==
        3
      )
        throw Error("chart day");
      await p.locator("#signal").click();
      await p.locator("#sec-look summary").first().press("Enter");
      await p.locator("#sec-look .why").first().waitFor();
      await p.locator('.rail a[href="#sec-sessions"]').click();
      await p.locator(".pair > label select").last().selectOption({ index: 3 });
      await p.locator(".trace select").first().press("Home");
      await p.locator("#tools-report summary").click();
      await p.locator("#tools-body tbody").waitFor();
      for (const width of [1024, 768, 390, 320]) {
        await p.setViewportSize({ width, height: 850 });
        console.log(
          width,
          await p.evaluate(() => [
            document.documentElement.scrollWidth,
            ...[...document.querySelectorAll("body *")]
              .filter(
                (n) =>
                  n.getBoundingClientRect().right > innerWidth + 1 &&
                  !n.closest(".tablewrap,.rail"),
              )
              .slice(0, 8)
              .map((n) => n.tagName + "." + n.className),
          ]),
        );
        if (width === 390)
          await p.screenshot({ path: out + "/narrow.png", fullPage: true });
      }
      await p.locator("#sec-usage .agents button").first().click();
      await p.waitForFunction(
        () => !document.querySelector("[aria-busy=true]"),
      );
      console.log(await p.locator("#scope-line").innerText());
      await p.locator("#agent-btn").click();
      await p.keyboard.press("Escape");
      if (await p.locator("#agent-panel").isVisible()) throw Error("picker");
    }
    child.kill();
    await p.close();
  }
  await browser.close();
})().catch((e) => {
  console.error(e.message);
  process.exit(1);
});
