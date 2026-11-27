// Pure presentation model for project-library cards. Song metadata is optional,
// so every field has a quiet fallback without inventing "Unknown" labels.

const clean = (value) => String(value || "").trim();
const sameLabel = (a, b) => clean(a).localeCompare(clean(b), undefined, { sensitivity: "base" }) === 0;

// A name with its Latin spelling in brackets when it has a separate one — the
// same form the toolbar uses (metadata.js projectName).
const withLatin = (value, latin) => (value && clean(latin) && !value.includes(clean(latin)) ? `${value} (${clean(latin)})` : value);

function durationLabel(seconds) {
  const total = Math.round(Number(seconds) || 0);
  if (!total) return "";
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}

export function projectCardInfo(project = {}) {
  const metadata = project.metadata && typeof project.metadata === "object" ? project.metadata : {};
  const projectName = clean(project.name) || clean(project.filename) || clean(project.job) || "Untitled project";
  const songTitle = withLatin(clean(metadata.title), metadata.titleLatin);
  const title = songTitle || projectName;
  const artist = withLatin(clean(metadata.artist), metadata.artistLatin);
  const album = clean(metadata.album);
  const year = clean(metadata.year);
  const filename = clean(project.filename);

  const songDetails = [artist, album, year].filter(Boolean);
  const context = songDetails.join(" · ") || (
    filename && !sameLabel(filename, title) ? filename : ""
  );
  const exported = Number.isFinite(project.export_version) ? `Export v${project.export_version}` : "Not exported";
  const utility = [durationLabel(project.duration), exported].filter(Boolean).join(" · ");

  return {
    title,
    context,
    utility,
    coverUrl: clean(metadata.coverArtUrl),
  };
}
