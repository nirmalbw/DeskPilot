// Optional Edge-only Playwright config. Do NOT run `npx playwright install` on low disk.
// Run manually if @playwright/test is installed and Edge is present:
//   npx playwright test --config playwright.config.ts
export default {
  testDir: "./tests/e2e",
  use: {
    baseURL: "http://127.0.0.1:5173",
    channel: "msedge",
    headless: true,
  },
};
