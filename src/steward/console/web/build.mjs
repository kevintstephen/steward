// Builds ../static/wallet.js, the one file the console page loads for the Wallet. Run after
// changing wallet.jsx or a version in package.json: npm install && npm run build.
import { build } from "esbuild";

await build({
  entryPoints: ["wallet.jsx"],
  outfile: "../static/wallet.js",
  bundle: true,
  format: "iife",
  minify: true,
  jsx: "automatic",
  platform: "browser",
  target: "es2020",
  define: { "process.env.NODE_ENV": '"production"', global: "globalThis" },
  loader: { ".css": "empty" },
  // Only reached in Node: the SDK falls back to the browser's own crypto.
  external: ["crypto"],
  legalComments: "eof",
  banner: {
    js: "/* Steward wallet, built from src/steward/console/web (npm run build). Includes Crossmint's SDK (Apache-2.0), Stytch's SDK (MIT) and React (MIT). */",
  },
  logLevel: "warning",
});
