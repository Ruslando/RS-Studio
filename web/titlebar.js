// The desktop window has no frame (launcher/main.js): its title bar is #titlebar, drawn
// in the app's colours. The window's own minimise, maximise and close buttons are laid over
// its right end, and the window has to be told what colours to give them, and how the app looks
// (the bar, the ground, the text) so that it opens in the same colours next time.
//
// A plain script, run right after the bar in index.html: the stylesheets are in by then, so
// the first paint already has the right buttons. A module would run only after the whole
// module graph had loaded. A browser tab has no such bar.
(() => {
  const bar = document.getElementById("titlebar");
  if (!bar || !window.desktop?.set_titlebar) return;

  // Any CSS colour (a token, a color-mix) as #rrggbb, by painting one pixel.
  const context = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  context.canvas.width = context.canvas.height = 1;
  const hex = (css) => {
    context.clearRect(0, 0, 1, 1);
    context.fillStyle = css;
    context.fillRect(0, 0, 1, 1);
    return "#" + [...context.getImageData(0, 0, 1, 1).data.slice(0, 3)].map((v) => v.toString(16).padStart(2, "0")).join("");
  };

  // The colours come from the theme's variables, which are final the moment the theme changes,
  // not from the painted colours, which a fade has not reached yet.
  const read = (element, name) => getComputedStyle(element).getPropertyValue(name).trim();
  let told = "";
  const tell = () => {
    const tokens = [read(bar, "--titlebar-bg"), read(bar, "--titlebar-fg"),
                    read(document.body, "--workspace-ground"), read(document.body, "--text")];
    const key = tokens.join("|");
    if (key === told) return;   // the same theme: nothing to convert or send
    told = key;
    const [color, symbolColor, ground, text] = tokens.map(hex);
    // Synchronous: the window has its buttons in the new colours before this page draws its next
    // frame, so they never trail it.
    window.desktop.set_titlebar({ color, symbolColor, ground, text });
  };

  // The theme is the root's data-theme (settings.js); nothing else changes these colours.
  new MutationObserver(tell).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  tell();
})();
