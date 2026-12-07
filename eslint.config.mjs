// Minimal flat config for the browser-side UI bundle. CI runs this
// report-only, so it flags issues without blocking; enable rules gradually.
const browserGlobals = {
  window: "readonly", document: "readonly", navigator: "readonly",
  location: "readonly", localStorage: "readonly", sessionStorage: "readonly",
  fetch: "readonly", WebSocket: "readonly", EventSource: "readonly",
  Worker: "readonly", URL: "readonly", Blob: "readonly", File: "readonly",
  FileReader: "readonly", FormData: "readonly", Headers: "readonly",
  Request: "readonly", Response: "readonly", AbortController: "readonly",
  setTimeout: "readonly", clearTimeout: "readonly", setInterval: "readonly",
  clearInterval: "readonly", console: "readonly", crypto: "readonly",
  TextDecoder: "readonly", TextEncoder: "readonly", atob: "readonly",
  btoa: "readonly", structuredClone: "readonly", queueMicrotask: "readonly",
  requestAnimationFrame: "readonly", cancelAnimationFrame: "readonly",
  CustomEvent: "readonly", Event: "readonly", HTMLElement: "readonly",
  AudioContext: "readonly", MediaRecorder: "readonly",
  speechSynthesis: "readonly", SpeechSynthesisUtterance: "readonly",
  indexedDB: "readonly", caches: "readonly", matchMedia: "readonly",
  getComputedStyle: "readonly", DOMParser: "readonly",
};

export default [
  {
    files: ["ui/static/**/*.js"],
    ignores: ["ui/static/vendor/**"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: browserGlobals,
    },
    rules: {
      "no-undef": "warn",
      "no-unused-vars": ["warn", { args: "none", vars: "local" }],
    },
  },
];
