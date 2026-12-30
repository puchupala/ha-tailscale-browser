# Changelog

## 0.2.6

- Fixed: every new agent session timed out after 30 seconds once a tab had crashed, for
  example when the machine ran out of memory. Playwright MCP is updated to 0.0.88.
- New option: maximum open tabs (off by default). Agents are told which tabs were closed.

## 0.2.5

- Unused desktop features are switched off: sharing links, app installer, command channel,
  gamepads, webcam and printing. The panel now has one viewer at a time.
- New option: microphone (off by default).

## 0.2.4

- Fixed: Google sign-ins were lost every time the app restarted.

## 0.2.3

- Smaller backups: browser caches that are re-created automatically are left out.

## 0.2.2

- New option: reopen the previous tabs when the app starts.

## 0.2.1

- Hardware acceleration is now two options, GPU rendering and hardware video encoding, so the
  Raspberry Pi 4's H.264 encoder can be used.

## 0.2.0

- New experimental option: hardware acceleration for the desktop.
- The desktop now streams at the browser window's logical size by default; a new option restores
  full HiDPI resolution.

## 0.1.1

- Fixed: log spam and wasted CPU from a nested Docker daemon the base image tried to start.

## 0.1.0

- First release.
