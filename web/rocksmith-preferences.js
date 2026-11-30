// Shared export timing preferences. Live diagnostics read these without
// loading the export dialog and its issue-list dependencies.
// Silence in front of the song, in seconds. Ignition 2025 asks for ten seconds;
// the export always puts in at least that much, and adds the two count-in
// measures when they need more. The setting is not exposed in the UI.
export const LEAD_IN_SECONDS = 10;

// The leading silence the next export will use: the live check times its
// issues the same way (a first note needs an empty first phrase before it).
export function rsLeadIn() {
  return LEAD_IN_SECONDS;
}
