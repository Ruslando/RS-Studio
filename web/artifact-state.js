// How the artifacts pane stands, per layer: folded sections, opened and closed
// rows, "Show ignored" and the occurrence a preview shows. Part of the project's
// view (project-view.js), so it comes back with the project and is no edit.
// What is ignored is not view state: it is saved with the project (issue-state.js).
import { S } from './store.js';

const laneId = () => S.state?.editLanes.find(lane => lane.active)?.id || 'song';

export const paneValue = (lane, name) => S.state?.paneView?.[`${lane}|${name}`];

// Only what differs from the default is kept: a falsy value drops the entry.
export function setPaneValue(lane, name, value) {
  if (!S.state) return;
  const view = S.state.paneView ||= {}, key = `${lane}|${name}`;
  if ((view[key] || false) === (value || false)) return;
  if (value) view[key] = value; else delete view[key];
  window.dispatchEvent(new Event('cw-pane-view-changed'));
}

// The pane's section headers stay in place while the active layer changes under
// them: syncPaneFolds sets each to what that layer left.
const folds = [];
export function paneFold(name, toggle, body, label, onFold) {
  const show = folded => {
    body.hidden = folded;
    toggle.title = `${folded ? 'Expand' : 'Collapse'} ${label}`;
    toggle.setAttribute('aria-controls', body.id);
    toggle.setAttribute('aria-expanded', String(!folded));
    toggle.setAttribute('aria-label', toggle.title);
  };
  const sync = () => show(!!paneValue(laneId(), `fold:${name}`));
  toggle.addEventListener('click', () => {
    const folded = !body.hidden;
    setPaneValue(laneId(), `fold:${name}`, folded);
    show(folded);
    if (folded) onFold?.();
  });
  sync();
  folds.push(sync);
}
export function syncPaneFolds() { for (const sync of folds) sync(); }
