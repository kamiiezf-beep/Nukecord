#!/usr/bin/env node
/**
 * demo — one real task, end to end, through the operator's own Brave.
 *
 * Task: search DuckDuckGo for a person, open the Wikipedia result, read the
 * birth date out of the infobox. Nothing synthetic: real profile, real input,
 * real navigation, real page text.
 *
 *   node tools/brave-bridge/demo.cjs
 */
const d = require("./cdp-driver.cjs");

const QUERY = "Claude Shannon";

async function main() {
  const started = Date.now();

  await d.attach({}).catch(() => d.attach({ index: 0 }));
  await d.dismissDialogs();

  await d.navigate("https://duckduckgo.com/");
  await d.wait({ selector: "#searchbox_homepage textarea", state: "visible", timeoutMs: 20000 });
  await d.type({ selector: "#searchbox_homepage textarea" }, QUERY, { submit: true });
  await d.wait({ selector: '[data-testid="result-title-a"]', state: "visible", timeoutMs: 25000 });

  const firstResult = await d.evaluate(`(() => {
    const a = document.querySelector('[data-testid="result-title-a"]');
    return a ? { text: a.innerText.trim(), href: a.href } : null;
  })()`);
  if (!firstResult) throw new Error("no search result rendered");

  await d.click({ selector: '[data-testid="result-title-a"]' });
  await d.wait({ selector: "#firstHeading", state: "visible", timeoutMs: 25000 });

  const article = await d.evaluate(`(() => {
    const heading = document.querySelector("#firstHeading");
    const born = document.querySelector(".infobox .bday") || document.querySelector(".infobox td");
    return {
      title: heading ? heading.innerText.trim() : document.title,
      url: location.href,
      born: born ? born.innerText.trim() : null,
    };
  })()`);

  const shot = await d.screenshot({ name: "demo-wikipedia" });

  console.log("--- task ---");
  console.log(`  searched     ${QUERY}`);
  console.log(`  top result   ${firstResult.text}`);
  console.log(`  opened       ${article.title} — ${article.url}`);
  console.log(`  birth date   ${article.born}`);
  console.log(`  screenshot   ${shot.path}`);
  console.log(`  wall clock   ${Date.now() - started}ms`);

  console.log("\n--- step log ---");
  console.log(d.report());
}

main().then(
  () => process.exit(0),
  (error) => {
    console.error(`\nDEMO FAILED: ${error && error.message ? error.message : error}`);
    console.error(d.report());
    process.exit(1);
  },
);
