// The mascot of the Gemini page: the extension icon as a small character that sits on the
// message box. It has a mood, which lasts, and acts, which are short and then end:
//   moods  "ok" (connected), "write" (Gemini is writing), "work" (a plan is running),
//          "ask" (a plan waits for an answer), "pending" (checking), "error" (no server)
//   acts   see ACTS; when nothing happens it picks one of IDLE_ACTS by itself
// buddy.css animates the drawing according to data-mood, data-act and data-face.
(() => {
  const SVG_NS = "http://www.w3.org/2000/svg";

  // [tag, class, attributes, children]
  const stroke = (d) => ["path", "ce-buddy-ink", { d }];
  const DRAWING = [
    ["g", "ce-buddy-figure", {}, [
      ["g", "ce-buddy-leg ce-buddy-leg-left", {}, [
        ["path", "ce-buddy-limb", { d: "M49 84v9" }],
        ["rect", "ce-buddy-shoe", { x: 41.5, y: 91.2, width: 12, height: 7.6, rx: 1 }],
      ]],
      ["g", "ce-buddy-leg ce-buddy-leg-right", {}, [
        ["path", "ce-buddy-limb", { d: "M71 84v9" }],
        ["rect", "ce-buddy-shoe", { x: 66.5, y: 91.2, width: 12, height: 7.6, rx: 1 }],
      ]],
      ["g", "ce-buddy-body", {}, [
        ["g", "ce-buddy-rest ce-buddy-arm-left", {}, [
          ["path", "ce-buddy-limb", { d: "M30 62h-9v14" }],
          ["rect", "ce-buddy-hand", { x: 17, y: 74, width: 8, height: 8, rx: 1.5 }],
        ]],
        ["g", "ce-buddy-rest ce-buddy-arm-right", {}, [
          ["path", "ce-buddy-limb", { d: "M90 62h9v14" }],
          ["rect", "ce-buddy-hand", { x: 95, y: 74, width: 8, height: 8, rx: 1.5 }],
        ]],
        ["rect", "ce-buddy-tile", { x: 28, y: 28, width: 64, height: 58, rx: 7 }],
        ["path", "ce-buddy-shine", { d: "M36 32h24" }],
        ["rect", "ce-buddy-screen", { x: 35, y: 36, width: 50, height: 35, rx: 3 }],
        ["g", "ce-buddy-face ce-buddy-prompt", {}, [
          ["path", "ce-buddy-ink ce-buddy-eye", { d: "M46 45l8 8l-8 8" }],
          ["path", "ce-buddy-ink ce-buddy-cursor", { d: "M61 61h12" }],
        ]],
        ["g", "ce-buddy-face ce-buddy-happy", {}, [
          stroke("M44 54l5 -6l5 6"), stroke("M66 54l5 -6l5 6"), stroke("M54 59v4h12v-4"),
        ]],
        ["g", "ce-buddy-face ce-buddy-focus", {}, [
          ["rect", "ce-buddy-pupil", { x: 46.8, y: 45.8, width: 6.4, height: 8.4, rx: 1 }],
          ["rect", "ce-buddy-pupil", { x: 66.8, y: 45.8, width: 6.4, height: 8.4, rx: 1 }],
          stroke("M57 58h6"),
        ]],
        ["g", "ce-buddy-face ce-buddy-wide", {}, [
          ["rect", "ce-buddy-pupil", { x: 45, y: 44, width: 9, height: 11, rx: 1.5 }],
          ["rect", "ce-buddy-pupil", { x: 66, y: 44, width: 9, height: 11, rx: 1.5 }],
          ["rect", "ce-buddy-pupil", { x: 57, y: 60, width: 6, height: 6, rx: 1 }],
        ]],
        ["g", "ce-buddy-face ce-buddy-dizzy", {}, [
          stroke("M45 45l9 9M54 45l-9 9"), stroke("M66 45l9 9M75 45l-9 9"), stroke("M52 64l4 -4l4 4l4 -4l4 4"),
        ]],
        ["g", "ce-buddy-face ce-buddy-yawning", {}, [
          stroke("M44 48h10"), stroke("M66 48h10"),
          ["rect", "ce-buddy-pupil", { x: 54, y: 55, width: 12, height: 12, rx: 2 }],
        ]],
        ["g", "ce-buddy-face ce-buddy-sleep", {}, [
          stroke("M44 53h10"), stroke("M66 53h10"), stroke("M58 61h4"),
        ]],
      ]],
      ["g", "ce-buddy-laptop", {}, [
        ["path", "ce-buddy-limb", { d: "M30 64h-7v18h6" }],
        ["path", "ce-buddy-limb", { d: "M90 64h7v18h-6" }],
        ["rect", "ce-buddy-lid", { x: 38, y: 65, width: 44, height: 23, rx: 1.5 }],
        ["path", "ce-buddy-lid-mark", { d: "M56 73l4 3.5l-4 3.5M62 80h4" }],
        ["rect", "ce-buddy-base", { x: 28, y: 86, width: 64, height: 4 }],
        ["rect", "ce-buddy-hand ce-buddy-type-left", { x: 28, y: 79, width: 8, height: 8, rx: 1.5 }],
        ["rect", "ce-buddy-hand ce-buddy-type-right", { x: 84, y: 79, width: 8, height: 8, rx: 1.5 }],
      ]],
    ]],
    ["g", "ce-buddy-prop ce-buddy-coffee", {}, [
      ["path", "ce-buddy-steam", { d: "M71 57v-6M77 57v-8" }],
      ["path", "ce-buddy-limb", { d: "M92 63v14h-8" }],
      ["path", "ce-buddy-mug-handle", { d: "M81 64h5v7h-5" }],
      ["rect", "ce-buddy-mug", { x: 67, y: 60, width: 14, height: 15, rx: 1.5 }],
      ["rect", "ce-buddy-hand", { x: 79, y: 73, width: 8, height: 8, rx: 1.5 }],
    ]],
    ["g", "ce-buddy-prop ce-buddy-balls", {}, [
      ["rect", "ce-buddy-c1", { x: 56, y: 18, width: 8, height: 8, rx: 1 }],
      ["rect", "ce-buddy-c2", { x: 56, y: 18, width: 8, height: 8, rx: 1 }],
      ["rect", "ce-buddy-c3", { x: 56, y: 18, width: 8, height: 8, rx: 1 }],
    ]],
    ["g", "ce-buddy-prop ce-buddy-bulb", {}, [
      ["path", "ce-buddy-c2", { d: "M53 4h14v10l-3 4h-8l-3 -4z" }],
      ["rect", "ce-buddy-base", { x: 56, y: 19, width: 8, height: 4 }],
      ["path", "ce-buddy-rays", { d: "M46 9h-6M74 9h6M48 0l-4 -4M72 0l4 -4" }],
    ]],
    ["g", "ce-buddy-prop ce-buddy-confetti", {}, Array.from({ length: 12 }, (_, i) =>
      ["rect", "ce-buddy-c" + (i % 4 + 1), {
        x: 57, y: 30, width: 5, height: i % 2 ? 5 : 8,
        style: "--x:" + Math.round(Math.cos((i / 11) * Math.PI) * 58) + "px;--y:" + (-34 - (i * 7) % 24) + "px",
      }])],
    ["path", "ce-buddy-prop ce-buddy-plane", { d: "M84 40l24 -10l-10 24l-4 -9z" }],
    ["g", "ce-buddy-prop ce-buddy-smoke", {}, [
      ["rect", "", { x: 40, y: 18, width: 8, height: 8, rx: 1 }],
      ["rect", "", { x: 56, y: 16, width: 10, height: 10, rx: 1 }],
      ["rect", "", { x: 73, y: 18, width: 7, height: 7, rx: 1 }],
    ]],
    ["g", "ce-buddy-notes", {}, [
      ["text", "", { x: 12, y: 34 }, "\u266a"],
      ["text", "", { x: 100, y: 28 }, "\u266b"],
    ]],
    ["text", "ce-buddy-question", { x: 55, y: 20 }, "?"],
    ["g", "ce-buddy-code", {}, [
      ["text", "", { x: 6, y: 40 }, "{ }"],
      ["text", "", { x: 98, y: 32 }, "</>"],
      ["text", "", { x: 27, y: 18 }, ";"],
    ]],
    ["g", "ce-buddy-zzz", {}, [
      ["text", "", { x: 92, y: 28 }, "z"],
      ["text", "", { x: 101, y: 18 }, "z"],
    ]],
  ];

  function draw([tag, name, attributes, content = []]) {
    const element = document.createElementNS(SVG_NS, tag);
    if (name) element.setAttribute("class", name);
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, String(value)));
    if (typeof content === "string") element.textContent = content;
    else element.append(...content.map(draw));
    return element;
  }

  // Length in ms (the CSS animations of an act last as long) and face.
  const ACTS = {
    cheer: [2400, "happy"], look: [3200, "focus"], coffee: [4200, "happy"], dance: [4000, "happy"],
    juggle: [4200, "wide"], hide: [4400, "focus"], yawn: [2800, "yawning"], idea: [2400, "wide"],
    watch: [1400, "focus"], send: [1600, "happy"], party: [3200, "happy"], oops: [3000, "dizzy"],
  };
  const IDLE_ACTS = ["cheer", "look", "coffee", "dance", "juggle", "hide", "yawn"];
  const MOOD_FACES = { ok: "prompt", write: "focus", work: "focus", ask: "wide", pending: "prompt", error: "sleep" };

  globalThis.createCodeExecBuddy = () => {
    const element = draw(["svg", "ce-buddy", { viewBox: "0 0 120 100", "aria-hidden": "true" }, DRAWING]);
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
    let mood = "";
    let act = "";
    let lastIdle = "";
    let timer = null;

    function rest() {
      clearTimeout(timer);
      act = "";
      delete element.dataset.act;
      element.dataset.face = MOOD_FACES[mood];
      if (mood === "ok") timer = setTimeout(playIdle, 5000 + Math.random() * 7000);
      // A long answer: now and then it has an idea.
      if (mood === "write" || mood === "work") timer = setTimeout(() => play("idea"), 7000 + Math.random() * 8000);
    }

    function playIdle() {
      if (document.hidden || calm.matches || !element.isConnected) {
        rest();
        return;
      }
      const choices = IDLE_ACTS.filter((name) => name !== lastIdle);
      lastIdle = choices[Math.floor(Math.random() * choices.length)];
      play(lastIdle);
    }

    function play(name) {
      if (!ACTS[name] || mood === "error" || mood === "pending") return;
      // Someone who types only gets a look, never the end of a reaction.
      if (name === "watch" && (mood !== "ok" || ["send", "party", "oops"].includes(act))) return;
      clearTimeout(timer);
      const [duration, face] = ACTS[name];
      if (act !== name || name !== "watch") {
        delete element.dataset.act;
        element.getBoundingClientRect(); // Lets the same act start again from the beginning.
        act = name;
        element.dataset.act = name;
        element.dataset.face = face;
      }
      timer = setTimeout(rest, duration);
    }

    function setMood(next) {
      if (next === mood) return;
      const previous = mood;
      mood = next;
      element.dataset.mood = next;
      // The reaction to a run starts just before the mood is "ok" again: let it finish.
      if (next === "ok" && ["party", "oops"].includes(act)) return;
      rest();
      if (next === "ok" && previous !== "ask") play("cheer");
    }

    return { element, play, setMood };
  };
})();
