// What the walkthrough says, and in what order. Pure data: no imports, no DOM,
// no globals, so tour.test.mjs can load it under Node and check every step
// against the markup. tour.js is the machinery; this is the whole script.
//
// A step is { target | sel | spot, title, body, do?, until? }.
//
//   target   an element ID, as a string — resolved when the step runs, never a
//            node. A step whose target is missing or has no size is SKIPPED, so
//            a chapter degrades on a score-only project (no stems) rather than
//            spotlighting nothing. This is the only kind tour.test.mjs can check
//            against index.html, so it is the one to reach for.
//   sel      a CSS selector, for what index.html does not contain: rows and
//            menus built in JS. Unchecked by the test — use an ID where there
//            is one.
//   spot     a rect drawn on the canvas, by name (SPOTS in tour.js). The stage
//            is one element, so a note, a bar or the playhead cannot be pointed
//            at any other way.
//   do       one of ACT: what the step does when it opens. Rule 24's ban on a
//            walkthrough that edits is about the READER'S project; a chapter
//            here opens the tutorial song first (`project`), which is rebuilt
//            per run and is in nobody's library.
//   until    one of UNTIL: advance when the reader has done the thing. `task`
//            names a single action; `tasks` lists several actions with their
//            own UNTIL predicates. Waiting steps show Skip and advance when all
//            tasks complete. Close asks before returning to the main menu.
//   allow    selector for the controls a waiting step accepts; allowSpot and
//            allowMenu cover canvas gestures and context-menu items.
//   back     one of ACT: run when the reader pages backwards off this step, to
//            put away whatever they were asked to open.
//
// A chapter is { label, done, project?, next?, steps }.
//
// `done` is the last step's primary, per chapter, and it names where you land
// (rule 20). Paging is the work; on the last card there is no more of it, so
// "Next" would lie.

// The side effects a step may have, and the states it may wait for. Names rather
// than functions so this module stays importable without a DOM; tour.js holds
// the implementations and the test holds the two sides together.
export function previousTourStep(chapter, step) {
  if (step > 0) return { chapter, step: step - 1 };
  const previous = Object.keys(TOURS).find((name) => TOURS[name].next === chapter);
  return previous ? { chapter: previous, step: TOURS[previous].steps.length - 1 } : null;
}

export const ACT = {
  tutorial: "tutorial",     // open the walkthrough's own song, rebuilt
  fretboard: "fretboard",   // the neck is off at launch
  fretboardShow: "fretboardShow", // reveal the neck during the overview
  sidebarOpen: "sidebarOpen",
  prepareSelect: "prepareSelect", // notes to select, none selected yet
  prepareChord: "prepareChord", // one note to stack a second on
  prepareDraw: "prepareDraw", // bring the bass line into view
  ensureLinkedCopy: "ensureLinkedCopy", // a reference with a pasted twin
  fileMenuOpen: "fileMenuOpen",
  fileMenuClose: "fileMenuClose",
  audioReady: "audioReady", // restore the compact neck and show the sidebar
  lanes: "lanes",           // so are the marker lanes
  seed: "seed",             // put the demo phrase in the active layer
  ensureDetectedNotes: "ensureDetectedNotes", // show the prepared result when Detect was skipped
  seedFirstPhrase: "seedFirstPhrase", // one copy for the reference lesson
  selectFirstPhrase: "selectFirstPhrase",
  ensureReference: "ensureReference",
  findSimilar: "findSimilar",
  prepareMatches: "prepareMatches",
  focusAlternative: "focusAlternative",
  demoSections: "demoSections",
  demoPhrases: "demoPhrases",
  demoTone: "demoTone",
  prepareEditNotes: "prepareEditNotes",
  prepareSliceNote: "prepareSliceNote",
  prepareEffectNote: "prepareEffectNote",
  traceOptions: "traceOptions", // show the prepared notes and their Editor settings
  prepareNavigation: "prepareNavigation",
  prepareShapeNotes: "prepareShapeNotes",
  selectShapeNotes: "selectShapeNotes",
  addUploadMode: "addUploadMode",
  addSeparateMode: "addSeparateMode",
  // What the reader opens for themselves has no action here. Opening the Add
  // audio menu and the two editors used to be steps that clicked for you, which
  // taught the window and hid the door: every one of them is now a card that
  // says where the door is and waits (UNTIL) for it to be opened.
  clear: "clear",           // empty it again
  bass: "bass",             // show the bass stem's spectrogram
  addBass: "addBass",       // reveal the tutorial's prepared bass audio
  // `back` uses these: a step that talked the reader into opening something puts
  // it away again when they page backwards, or Back lands on "open the window"
  // with the window still open.
  addMenuClose: "addMenuClose",
  addMenuOpen: "addMenuOpen",
  bassRemove: "bassRemove",
  stemEditOpen: "stemEditOpen",
  stemEditOpenIfClosed: "stemEditOpenIfClosed",
  stemEditClose: "stemEditClose",
  layerEditClose: "layerEditClose",
  tempoPopClose: "tempoPopClose",
  tempoPopOpen: "tempoPopOpen",
  detectClose: "detectClose",
  detectOpen: "detectOpen",
  closeWindows: "closeWindows",
  options: "options",       // open Editor options
  optionsClose: "optionsClose",
  fbEdit: "fbEdit",         // put the neck in edit mode
  rsExport: "rsExport",     // open the Rocksmith export window
  rsExportClose: "rsExportClose",
  metroPlay: "metroPlay",   // play with the click on
  metroEnable: "metroEnable", // turn the click on without starting playback
  tempoReady: "tempoReady", // stop playback and bring the first flag into view
  tempoFix: "tempoFix",
  stop: "stop",
  stopReset: "stopReset",
};

// A waiting step names both the result it needs and the controls that may
// produce it. The guard in tour.js drops unrelated interactions while it waits.
export const UNTIL = {
  playing: "playing",       // the reader pressed play
  notes: "notes",           // the note count in the project changed
  refs: "refs",             // a reference group was made
  tempo120: "tempo120",     // the grid is on the song's real tempo
  tempoPosition: "tempoPosition", // BPM and first-beat position are both correct
  frame: "frame",           // a detect frame was dragged
  detectPanel: "detectPanel",
  detectFinished: "detectFinished",
  selection: "selection",   // something on the stage got selected
  fretboardEdit: "fretboardEdit", // the neck entered edit mode
  fretboardVisible: "fretboardVisible",
  fretboardOverride: "fretboardOverride",
  fretboardHandHold: "fretboardHandHold",
  matches: "matches",
  notePosition: "notePosition",
  noteLength: "noteLength",
  noteEffects: "noteEffects",
  menuOpened: "menuOpened",
  noteNavigation: "noteNavigation",
  shapeGroup: "shapeGroup",
  tempoPop: "tempoPop",     // the tempo/meter flag was clicked open
  addMenu: "addMenu",       // the Add audio menu was opened
  bass: "bass",             // the bass arrived in the audio list
  stemEditor: "stemEditor", // the audio editor was opened
  layerEditor: "layerEditor",
  chord: "chord",           // two notes start together
  clipboard: "clipboard",   // something was copied
  refCopies: "refCopies",   // a reference gained an occurrence
  capo: "capo",             // the layer's capo moved
};

// The chapter the Walkthrough card on the landing page starts. Every other
// chapter is reached from it by `next`, which tour.test.mjs walks — a chapter
// nothing hands over to is data nobody can read.
export const FIRST = "editor";




// The chapters, in the order they are meant to be read. Each one hands over to
// the next (`next`), so the whole thing is one ride from the Help menu's first
// row while any single topic is still replayable on its own.
//
// The voice is a person showing you around: "let's", "you can", contractions,
// and the fact stated plainly when a fact is what is needed. It is chattier than
// anything else in the app because a card is the one surface allowed to explain
// (rule 24) — and it still stops at the fact (rule 28). What that rules out is
// the volunteered detail: name the thing, say what it is for, move on. "The
// speed chip slows the take without dropping its pitch" is an answer to a
// question the reader has not asked.
//
// A title is what the thing is called. Not a sentence, not a claim, not a joke.
export const TOURS = {
  editor: {
    label: "Introduction",
    project: ACT.tutorial,
    next: "overview",
    done: "Next: Overview",
    steps: [
      {
        noSpot: true,
        title: "Welcome",
        body: "Welcome to RS Studio. This walkthrough shows the main features.",
      },
    ],
  },

  overview: {
    label: "Overview",
    project: ACT.tutorial,
    next: "audio",
    done: "Next: Audio",
    steps: [
      {
        noSpot: true,
        title: "Overview",
        body: "These are the main areas.",
      },
      {
        target: "transport",
        title: "Toolbar",
        body: "The toolbar has tools and settings.",
      },
      {
        do: ACT.sidebarOpen,
        target: "sidebar",
        title: "Sidebar",
        body: "The sidebar has your audio and note layers.",
        placement: "right",
      },
      {
        spot: "editorArea",
        title: "Editing panel",
        body: "Edit your notes here.",
      },
      {
        do: ACT.fretboardShow,
        target: "fretboardPanel",
        title: "Fretboard",
        body: "The fretboard and tablature are at the bottom.",
      },
    ],
  },

  audio: {
    label: "Audio",
    project: ACT.tutorial,
    next: "notes",
    done: "Next: Notes",
    steps: [
      {
        do: ACT.audioReady,
        target: "stemsSection",
        title: "Reference audio",
        body: "Your audio is under Audio layers. Each project needs a main track.",
      },
      {
        do: ACT.addMenuOpen,
        sel: ".stem-add-menu",
        title: "More audio sources",
        body: "Separate instruments from the song, or upload audio files.",
        lockApp: true,
        allow: ".stem-add-menu select",
        back: ACT.addMenuClose,
      },
    ],
  },

  notes: {
    label: "Notes",
    project: ACT.tutorial,
    next: "drawing",
    done: "Next: Note editor",
    steps: [
      {
        do: ACT.addBass,
        back: ACT.bassRemove,
        target: "layersSection",
        title: "Note layers",
        body: "Each note layer is one part.",
      },
      {
        do: ACT.stemEditOpenIfClosed,
        back: ACT.layerEditClose,
        target: "spLayer",
        title: "Layer settings",
        body: "Set instrument, tuning and arrangement here.",
        placement: "right",
      },
    ],
  },

  drawing: {
    label: "Note editor",
    project: ACT.tutorial,
    next: "detect",
    done: "Next: Detecting notes",
    steps: [
      {
        do: ACT.bass,
        spot: "spectrogramArea",
        title: "Place a note",
        body: "Double-click the spectrogram to add a note.",
        until: UNTIL.notes,
        task: "Double-click to place a note",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
      {
        do: ACT.prepareChord,
        spot: "spectrogramArea",
        title: "Chords",
        body: "Double-click above or below this note to make a chord.",
        until: UNTIL.chord,
        task: "Add a note above or below it",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
      {
        do: ACT.prepareDraw,
        spot: "phraseArea",
        title: "Draw a line",
        body: "Hold [[Ctrl]] and drag along the bright lines.",
        until: UNTIL.notes,
        task: "Draw a line to add notes",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
      {
        do: ACT.prepareSelect,
        spot: "spectrogramArea",
        title: "Selecting",
        body: "Hold [[Shift]] and drag a box.",
        until: UNTIL.selection,
        task: "Select notes with [[Shift]]",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        allowKeys: ["Shift"],
        requireModifier: "Shift",
        placement: "top-right",
      },
      {
        do: ACT.prepareEditNotes,
        spot: "spectrogramArea",
        title: "Move and resize",
        body: "Drag a note to move it. Drag its edge to change the length.",
        until: UNTIL.noteLength,
        tasks: [
          { label: "Move a note", until: UNTIL.notePosition },
          { label: "Change a note's length", until: UNTIL.noteLength },
        ],
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
      {
        do: ACT.selectFirstPhrase,
        spot: "spectrogramArea",
        title: "Groups",
        body: "This also works for a selection.",
        until: UNTIL.noteLength,
        tasks: [
          { label: "Move the group", until: UNTIL.notePosition },
          { label: "Resize the group", until: UNTIL.noteLength },
        ],
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
      {
        do: ACT.prepareSliceNote,
        spot: "spectrogramArea",
        title: "Splitting notes",
        body: "Hold [[S]] and drag across a note to split it.",
        until: UNTIL.notes,
        task: "Split a note with [[S]]",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        allowKeys: ["s", "S"],
        requireModifier: "S",
        placement: "top-right",
      },
      {
        do: ACT.prepareEffectNote,
        spot: "spectrogramArea",
        title: "Note effects",
        body: "Right-click a note or chord to add effects.",
        until: UNTIL.noteEffects,
        tasks: [
          { label: "Open the note's context menu", until: UNTIL.menuOpened },
          { label: "Apply a note effect", until: UNTIL.noteEffects },
        ],
        optional: true,
        allowSpot: "stage",
        allowButton: 2,
        allow: ".ctxmenu",
        allowMenu: "noteEffects",
        menuSpot: true,
        placement: "top-right",
      },
    ],
  },

  detect: {
    label: "Detecting notes",
    project: ACT.tutorial,
    next: "repeats",
    done: "Next: References",
    steps: [
      {
        do: ACT.clear,
        spot: "spectrogramArea",
        title: "Detection",
        body: "Right-click an empty area and select Detect notes.",
        until: UNTIL.detectPanel,
        tasks: [
          { label: "Open the context menu", until: UNTIL.menuOpened },
          { label: "Choose Detect notes", until: UNTIL.detectPanel },
        ],
        optional: true,
        allowSpot: "stage",
        allowButton: 2,
        allowMenu: "Detect notes",
        allowMenuInspect: true,
        menuSpot: true,
        lockCard: true,
        placement: "top-right",
      },
      {
        do: ACT.detectOpen,
        back: ACT.detectClose,
        target: "detectPanel",
        title: "Pick a model",
        body: "Notes go to the active layer. Use torchcrepe for bass and single notes.",
        detectModel: "torchcrepe",
        until: UNTIL.detectFinished,
        task: "Detect notes with torchcrepe",
        stay: true,
        placement: "side",
        optional: true,
        freeApp: "#detectPanel, #actionConfirmBackdrop, #confirmBackdrop",
      },
    ],
  },

  repeats: {
    label: "References",
    project: ACT.tutorial,
    next: "fretboard",
    done: "Next: The fretboard",
    steps: [
      {
        do: ACT.seedFirstPhrase,
        spot: "spectrogramArea",
        title: "References",
        body: "A reference lets you reuse a part. Select the notes, right-click, then Reference > Create from selection.",
        until: UNTIL.refs,
        tasks: [
          { label: "Select the notes with [[Shift]]", until: UNTIL.selection },
          { label: "Group them into a reference", until: UNTIL.refs },
        ],
        optional: true,
        allowSpot: "stage",
        allowButtons: [0, 2],
        allowKeys: ["Shift"],
        requireModifier: "Shift",
        allowMenu: "Create from selection",
        menuSpot: true,
        lockCard: true,
        placement: "top-right",
      },
      {
        do: ACT.ensureReference,
        spot: "spectrogramArea",
        title: "Linked copies",
        body: "Click the number of the copy and press [[Ctrl]]+[[C]]. Click after the copy, press [[Ctrl]]+[[V]] and select Paste as reference.",
        until: UNTIL.refCopies,
        tasks: [
          { label: "Copy the reference", until: UNTIL.clipboard },
          { label: "Paste it as a reference", until: UNTIL.refCopies },
        ],
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        allowKeys: ["Control", "c", "C", "v", "V"],
        allow: "#pasteBackdrop",
        placement: "top-right",
      },
      {
        do: ACT.ensureLinkedCopy,
        spot: "spectrogramArea",
        title: "Editing a reference",
        body: "The copies are linked. Move a note in one of them.",
        until: UNTIL.notePosition,
        task: "Move a note in a copy",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
      {
        do: ACT.findSimilar,
        spot: "spectrogramArea",
        title: "Find similar",
        body: "Right-click and select Find similar passage.",
        until: UNTIL.matches,
        tasks: [
          { label: "Open the context menu", until: UNTIL.menuOpened },
          { label: "Find a similar passage", until: UNTIL.matches },
        ],
        optional: true,
        allowSpot: "stage",
        allowButton: 2,
        allowMenu: "Find similar passage",
        menuSpot: true,
        placement: "top-right",
      },
      {
        do: ACT.prepareMatches,
        spot: "spectrogramArea",
        title: "Paste it in",
        body: "Hover a match to listen. Click to paste your notes.",
        until: UNTIL.notes,
        task: "Paste notes into a match",
        allow: "#pasteBackdrop",
        optional: true,
        allowSpot: "stage",
        allowButton: 0,
        placement: "top-right",
      },
    ],
  },

  fretboard: {
    label: "The fretboard",
    project: ACT.tutorial,
    next: "markers",
    done: "Next: Markers",
    steps: [
      {
        do: ACT.fretboard,
        target: "fretboardChevron",
        title: "The neck",
        body: "Press [[F]] to open the fretboard.",
        until: UNTIL.fretboardVisible,
        task: "Open the fretboard",
        allow: "#fretboardToggle, #fretboardChevron",
        allowKeys: ["f", "F"],
      },
      {
        do: ACT.focusAlternative,
        target: "fretboardStage",
        title: "Fingering and hand position",
        body: "Numbers show the fingers. Highlighted frets show the hand position. Pause and select a note to change it.",
        until: UNTIL.fretboardEdit,
        task: "Explore the paused fretboard",
        optional: true,
        allow: "#fretboardStage",
      },
      {
        do: ACT.fbEdit,
        target: "fretboardStage",
        title: "Other positions",
        body: "While paused, outlines show other positions. Select the note on fret 10.",
        until: UNTIL.fretboardOverride,
        task: "Choose the 10th fret",
        optional: true,
        freeApp: "#fretboardStage",
      },
      {
        target: "fretboardStage",
        title: "Override settings",
        body: "An override guides later notes. Click Recalculate position to choose again.",
      },
      {
        target: "fretboardStage",
        title: "Hand positions",
        body: "Select a hand position below the board. Auto resets it.",
        until: UNTIL.fretboardHandHold,
        task: "Pick a hand position below the board",
        optional: true,
        freeApp: "#fretboardStage",
      },
      {
        do: ACT.fbEdit,
        target: "fretboardStage",
        title: "Capo",
        body: "Set the capo in the layer settings.",
        until: UNTIL.capo,
        task: "Set a capo in the layer settings",
        optional: true,
        freeApp: "#lanes",
      },
    ],
  },

  markers: {
    label: "Markers",
    project: ACT.tutorial,
    next: "export",
    done: "Next: Exporting",
    steps: [
      {
        do: ACT.lanes,
        spot: "markerArea",
        title: "Markers",
        body: "Markers are optional. Press [[L]] to show them.",
      },
      {
        do: ACT.tempoReady,
        spot: "tempoMarker",
        title: "Tempo",
        body: "The tempo flag sets the grid. Check it with the metronome. Add a flag where the tempo changes.",
      },
      {
        do: ACT.demoSections,
        spot: "sectionFlags",
        title: "Sections",
        body: "Sections become practice sections in Rocksmith.",
      },
      {
        do: ACT.demoPhrases,
        spot: "phraseFlags",
        title: "Phrases",
        body: "Phrases also set practice regions in Rocksmith.",
      },
      {
        do: ACT.demoTone,
        spot: "toneFlags",
        title: "Tone switches",
        body: "Tone switches change the tone during the song.",
      },
    ],
  },

  export: {
    label: "Exporting",
    project: ACT.tutorial,
    done: "Stay here",
    steps: [
      {
        do: ACT.fileMenuOpen,
        back: ACT.fileMenuClose,
        target: "fileMenu",
        title: "Export",
        body: "Save and export in the File menu.",
        lockApp: true,
      },
      {
        do: ACT.fileMenuOpen,
        target: "saveAs",
        title: "Saving your project",
        body: ".chart saves the project with audio.",
        lockApp: true,
      },
      {
        do: ACT.fileMenuOpen,
        target: "menuExportModernGp",
        title: "Guitar Pro",
        body: "Export tabs as .gp, or .gp5 for older programs.",
        lockApp: true,
      },
      {
        do: ACT.rsExport,
        back: ACT.rsExportClose,
        target: "rocksmithExportModal",
        title: "Rocksmith",
        body: "Set song data, arrangements and version before the export.",
        lockApp: true,
      },
      {
        do: ACT.rsExportClose,
        back: ACT.rsExport,
        noSpot: true,
        title: "Done",
        body: "You can start the walkthrough again from the start screen.",
      },
    ],
  },
};
