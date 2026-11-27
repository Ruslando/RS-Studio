// Rocksmith colours its strings, from the low E up: red, yellow, blue, orange, green, purple.
// It knows six. For an added low string this follows RSMods' extended range ("Zag", DLL/Mods/
// ExtendedRangeMode.hpp): E to B keep their colours and the string under the low E is teal.
// RSMods has nothing for a second one under that (null: the caller's own).
// The board's string 0 is the highest, so the colour counts from the other end. `extraLow` is
// how many strings sit under the low E; by default a guitar's, which a bass must say itself.
export const RS_STRING_COLORS = 6;
export function rsStringKey(string, strings, extraLow = Math.max(0, strings - RS_STRING_COLORS)) {
  const fromE = strings - 1 - Math.round(string) - extraLow;
  if (fromE === -1) return "stringLow";
  return fromE >= 0 && fromE < RS_STRING_COLORS ? `string${fromE}` : null;
}
