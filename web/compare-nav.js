// The compare bar keeps grouping (Fine, Balanced, Whole) out of the way: it rarely changes,
// so it opens from a button instead of taking room in the bar.
const bar = () => document.getElementById("repeatNavigator");
const set = open => {
  const nav = bar(), btn = document.getElementById("repeatModeBtn");
  if (!nav || !btn) return;
  nav.classList.toggle("show-mode", open);
  btn.setAttribute("aria-expanded", String(open));
};
document.addEventListener("click", e => {
  const btn = e.target.closest?.("#repeatModeBtn");
  if (btn) { set(btn.getAttribute("aria-expanded") !== "true"); return; }
  if (!e.target.closest?.("#repeatModeGroup")) set(false);
});
document.addEventListener("keydown", e => { if (e.key === "Escape" && bar()?.classList.contains("show-mode")) { set(false); } });
