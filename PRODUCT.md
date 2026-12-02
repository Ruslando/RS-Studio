# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

When the needs of two groups conflict, the group higher in this list wins.

1. **New charters (primary).** They want to get a song into Rocksmith 2014 and have little or no charting experience.
2. **Experienced charters.** They make Rocksmith 2014 custom songs (CDLC) and know the existing tools, such as DLC Builder.
3. **Transcribing musicians.** They mainly want to write down a song from its audio. Rocksmith export is optional for them.

## Product Purpose

RS Studio is a local editor for audio transcription and Rocksmith 2014 CDLC export. A user takes a song from audio to notes to a Rocksmith package in the same app.

## Positioning

- **Edit on the sound.** The user places and checks notes directly on the spectrogram.
- **One app, start to end.** Audio, stem separation, notes, checks and the finished CDLC are in one app. On Windows, Rocksmith export also needs Wwise, a separate program.

Automatic detection and local operation are capabilities of the product. They are not its main claims.

## Operating Context

- A desktop app: an Electron window around a web interface that a local server provides. The interface can also open in a browser.
- Windows has an installer that downloads the necessary files at the first start and then keeps the app up to date. Windows and Linux can also run from source.
- Typical flow: start a project from audio or a Guitar Pro file, separate stems, detect or draw notes, set tempo, sections, phrases and tones, edit fingering on the fretboard, resolve export issues, then export.
- Models are optional downloads.

## Capabilities and Constraints

- Spectrogram editing with several views, split view, and a compare view for repeated passages.
- Stem separation, note detection, tempo map detection and concert pitch estimation.
- Note layers and audio layers. A fretboard with planned hand positions and editable fingering.
- Guitar Pro import.
- Rocksmith 2014 export with DLC Builder's arrangement checks shown at the notes. The export stops while unresolved issues remain. The result is a package with DLC Builder project files, or only the .psarc file.
- Tone presets with DLC Builder's gear catalogue.
- DLC Builder issue IDs, titles, detection rules, severity and importance flags stay as DLC Builder defines them. See `docs/issue-catalogue.md`.
- The interface is in English. Export accepts an optional Japanese title and artist.
- The app is self-contained: fonts and other interface assets ship with it.
- The feature set is not final: features are still being added and removed. Check the list above against the app before you rely on it.
- Paused: work on the walkthrough waits until the feature set is final. Its button on the home screen is disabled for that reason. Do not design or enable it until the owner resumes the work.

## Brand Commitments

- Name: RS Studio.
- Existing app icon: `assets/icon.png`.
- Voice: simple, direct English everywhere in the app. Use ASD-STE100 Issue 9 as the writing reference: short complete sentences, active voice, consistent names, direct instructions and no contractions. Keep instructions within 20 words per sentence and descriptions within 25. Keep technical music and Rocksmith terms. The term list and the full rules are in `docs/issue-catalogue.md`. Do not claim formal STE compliance without a full vocabulary review.
- License: Apache-2.0. Keep the third-party notices in `NOTICE` and `licenses/`.

## Evidence on Hand

- Release notes in `docs/release-notes/`.
- Feature documentation in `docs/`.
- Example material in `examples/`.
- Not on hand: user research, testimonials, usage data and benchmarks. Do not invent them.

## Product Principles

1. **A new charter can finish.** Design each step so that a person without charting experience knows what to do next. Keep the speed and control that experienced charters need.
2. **The sound is the reference.** Keep the spectrogram central. Notes and detection results must be easy to check against it.
3. **No unnecessary handoffs.** A task between audio and finished CDLC belongs in the app. State external requirements clearly.
4. **Explain each problem where it occurs.** Show what is wrong, where it is, and what the user can do.

## Accessibility & Inclusion

These are requirements for all future design work. No full review of the current app against them is on record.

- Meet WCAG 2.2 AA, including readable contrast, full keyboard use and visible focus.
- Do not use colour alone. Strings, layers and error states must stay clear to colour-blind users.
- Use the voice rules in Brand Commitments for all interface text.
