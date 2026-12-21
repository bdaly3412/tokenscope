const { chromium } = require("playwright"),
  fs = require("fs"),
  { spawn } = require("child_process");
(async () => {
  const b = await chromium.launch(),
    dir = __dirname,
    phase = process.argv[2];
  fs.mkdirSync(dir + "/" + phase, { recursive: true });
  for (const n of [65, 6500]) {
    const server = spawn(
      process.env.PYTHON,
      [dir + "/bench/serve.py", process.cwd(), dir + "/" + n, "18126"],
      { stdio: "inherit" },
    );
    try {
      const p = await b.newPage({ viewport: { width: 1440, height: 960 } });
      p.on("pageerror", (e) => console.log(e.message));
      await p.waitForTimeout(1800);
      for (let i = 0; i < 60; i++) {
        try {
          await p.goto("http://127.0.0.1:18126");
          break;
        } catch {}
      }
      await p.waitForFunction(() => window.__ready, null, { timeout: 3000 });
      console.log("ready");
      for (let i = 0; i < 3; i++) {
        const m = await p.evaluate(() => openTab());
        console.log(n, i, m.marks.any, m.marks.complete, m.maxFrameGap);
        if (i < 2) {
          await p.evaluate(() => closeTab());
          await p.waitForTimeout(100);
        }
      }
      if (n === 65)
        for (const app of ["desktop", "plugin"]) {
          if (app === "plugin") {
            await p.evaluate(async () => {
              closeTab();
              const { React, createRoot } = await import("/h/vendor.js");
              document.querySelector("#tokenscope-desktop-style").remove();
              window.__HERMES_PLUGIN_SDK__ = {
                React,
                hooks: React,
                components: { Button: "button" },
                fetchJSON: (u) => fetch(u).then((x) => x.json()),
              };
              window.__HERMES_PLUGINS__ = {
                register: (id, C) =>
                  createRoot(
                    document.body.appendChild(document.createElement("main")),
                  ).render(React.createElement(C)),
              };
              document.querySelector("#root").hidden = true;
            });
            await p.addStyleTag({ path: "dashboard/dist/style.css" });
            await p.addScriptTag({ path: "dashboard/dist/index.js" });
            await p.waitForSelector(".ts-page[aria-busy=false]");
          }
          await p.addStyleTag({
            content:
              ".ts-root,#root{height:auto!important} :root{--midground:var(--ui-text-primary);--background:var(--ui-bg-editor);--color-card:var(--ui-bg-card);--color-border:#888}html,body{height:auto;background:var(--ui-bg-editor);color:var(--ui-text-primary)}",
          });
          for (const theme of ["dark", "light"]) {
            await p.evaluate((t) => {
              document.documentElement.style.cssText =
                t === "dark"
                  ? ""
                  : "--ui-bg-editor:white;--ui-bg-card:#f0f2f5;--ui-text-primary:#16181c;--ui-text-secondary:#50555a";
            }, theme);
            await p.waitForTimeout(200);
            await p.screenshot({
              path: dir + "/" + phase + "/" + app + "-" + theme + ".png",
              fullPage: true,
            });
            if (phase === "after") {
              await p.evaluate(require("axe-core").source);
              console.log(
                app,
                theme,
                await p.evaluate(async () =>
                  (
                    await axe.run(document.querySelector(".ts-page"))
                  ).violations.map((v) => [
                    v.id,
                    v.nodes[0].target,
                    v.nodes[0].failureSummary.slice(0, 150),
                  ]),
                ),
              );
              await p.locator(".ts-nav button").nth(4).press("Enter");
              console.log(
                "focus",
                await p.evaluate(() => document.activeElement.id),
              );
              await p.setViewportSize({ width: 390, height: 844 });
              console.log(
                "width",
                await p.evaluate(() => document.documentElement.scrollWidth),
              );
              await p.setViewportSize({ width: 1440, height: 960 });
              await p.evaluate(() => {
                document.activeElement.blur();
                scrollTo(0, 0);
              });
            }
          }
        }
      await p.close();
    } finally {
      server.kill();
    }
  }
  await b.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
