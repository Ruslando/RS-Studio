// Rocksmith colours its strings, lowest first: red, yellow, blue, orange, green, purple.
// The board's string 0 is the highest, so the colour counts from the other end. A seventh
// string or more has no Rocksmith colour (null: the caller's own).
export const RS_STRING_COLORS = 6;
export function rsStringKey(string, strings) {
  const fromLow = strings - 1 - Math.round(string);
  return fromLow >= 0 && fromLow < RS_STRING_COLORS ? `string${fromLow}` : null;
}
