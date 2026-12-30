// Draws the badges beside this file: `node assets/badges/make.cjs` (needs Playwright).
const { chromium } = require("playwright");

const RED = "#cf222e", BLUE = "#0969da", ORANGE = "#9a5b00", GREEN = "#1a7f37", GRAY = "#57606a";
const SHIELD = '<path d="M8 1.5 13.5 3.5v4c0 3.4-2.3 5.8-5.5 7-3.2-1.2-5.5-3.6-5.5-7v-4z"/>';
const BRACKETS = '<path d="M5.5 4 1.5 8l4 4M10.5 4l4 4-4 4"/>';
const WARNING = '<path d="M8 2 14.5 13.5h-13zM8 6.5v3M8 11.5v.2"/>';
const FLASK = '<path d="M6 1.5h4M6.8 1.5v5L3 13a1 1 0 0 0 .9 1.5h8.2A1 1 0 0 0 13 13L9.2 6.5v-5M5 10.5h6"/>';
const PAGE = '<path d="M3.5 1.5h6l3 3v10h-9zM6 8h4M6 11h4"/>';
const BADGES = {
  "security": [RED, "Security", SHIELD],
  "correctness": [BLUE, "Logic", BRACKETS],
  "matching": [BLUE, "Matching", BRACKETS],
  "parity": [BLUE, "Parity", BRACKETS],
  "fix-works": [BLUE, "Fix", BRACKETS],
  "error-path": [ORANGE, "Error path", WARNING],
  "input-edges": [ORANGE, "Edge cases", WARNING],
  "test-realism": [GREEN, "Tests", FLASK],
  "docs-truth": [GRAY, "Docs", PAGE],
  "repo-rule": [GRAY, "Repo rule", PAGE],
};
const STYLE = `body { margin: 0; background: transparent } span { display: inline-flex; align-items: center;
  gap: 5px; height: 20px; padding: 0 8px 0 7px; border-radius: 10px; color: #fff; white-space: nowrap;
  font: bold 11.5px/20px "Liberation Sans", Arial, sans-serif }`;

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ deviceScaleFactor: 3 });
  for (const [name, [color, label, shape]] of Object.entries(BADGES)) {
    await page.setContent(`<style>${STYLE}</style><span style="background: ${color}"><svg width="12" height="12"
      viewBox="0 0 16 16" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round"
      stroke-linejoin="round">${shape}</svg>${label}</span>`);
    await page.locator("span").screenshot({ path: `${__dirname}/${name}.png`, omitBackground: true });
  }
  await browser.close();
})();
