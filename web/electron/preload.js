/*
 * preload.js — nothing but the version string.
 *
 * The UI talks to the backend over HTTP, so it needs no privileged bridge.
 * Keeping this empty is the point: no node in the renderer.
 */

const { contextBridge } = require("electron");

contextBridge.exposeInMainWorld("nukecord", {
  shell: "electron",
  version: process.versions.electron,
});
