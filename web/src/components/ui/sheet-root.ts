// Where a sheet opened from inside another sheet renders: the app shell, not inside the sheet
// (an animating sheet's transform would trap a fixed overlay) and not the body (the shell is what
// follows the keyboard, lib/viewport.ts, so a focused field stays above it).
export const sheetRoot = (): HTMLElement => document.querySelector<HTMLElement>('.app-shell') ?? document.body
