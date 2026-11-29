/* Stamp Nukecord's identity into the packed app exe.
 *
 * electron-builder's `signAndEditExecutable` covers two jobs at once: signing,
 * and rewriting the exe's version resource so Windows shows Nukecord instead of
 * the Electron binary it was built from. There is no cert here, so signing is
 * dead weight — but turning the flag off also turned off the rewrite, and the
 * installed app reported "GitHub, Inc. / Electron 33.4.11" in Task Manager and
 * file Properties.
 *
 * Turning it on instead makes electron-builder fetch `winCodeSign` for rcedit.
 * That archive holds macOS .dylib symlinks, which Windows refuses to create
 * without Developer Mode, so the extraction fails and the build dies. It
 * re-downloads into a new hash directory each attempt, so pre-extracting the
 * cache does not help either.
 *
 * rcedit itself is a plain Windows binary and does not care about symlinks.
 * This hook runs after the app directory is packed and before the NSIS
 * installer is built, so the stamped exe is the one that gets installed.
 */
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const VERSION_STRINGS = {
  CompanyName: "kamiiezf-beep",
  ProductName: "Nukecord",
  FileDescription: "Nukecord control surface",
  LegalCopyright: "Copyright (c) kamiiezf-beep",
};

function findRcedit() {
  const cache = path.join(os.homedir(), "AppData", "Local", "electron-builder", "Cache", "winCodeSign");
  if (!fs.existsSync(cache)) return null;
  for (const entry of fs.readdirSync(cache, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const candidate = path.join(cache, entry.name, "rcedit-x64.exe");
    if (fs.existsSync(candidate)) return candidate;
  }
  return null;
}

exports.default = async function stampExe(context) {
  const target = path.join(context.appOutDir, "Nukecord.exe");
  if (!fs.existsSync(target)) {
    throw new Error(`stamp-exe: no exe at ${target}`);
  }

  const rcedit = findRcedit();
  if (!rcedit) {
    // Not fatal: a build without the stamp still runs, it just reports the
    // Electron identity. Say so loudly instead of failing the installer.
    console.warn("stamp-exe: rcedit not found in the electron-builder cache - exe left unstamped");
    return;
  }

  const version = context.packager.appInfo.version;
  const args = [target];
  for (const [key, value] of Object.entries(VERSION_STRINGS)) {
    args.push("--set-version-string", key, value);
  }
  args.push("--set-file-version", version, "--set-product-version", version);

  const icon = path.join(__dirname, "icon.ico");
  if (fs.existsSync(icon)) args.push("--set-icon", icon);

  execFileSync(rcedit, args, { stdio: "inherit" });
  console.log(`stamp-exe: ${path.basename(target)} -> ${VERSION_STRINGS.ProductName} ${version}`);
};
