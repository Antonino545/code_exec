// Small helpers the other content scripts share: messaging, elements and icons.
(() => {
  // The background script makes the requests that the server refuses to the page.
  function askBackground(message) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage(message, (response) => {
        const runtimeError = chrome.runtime.lastError;
        if (runtimeError) {
          reject(new Error(runtimeError.message));
        } else if (!response || !response.ok) {
          reject(new Error((response && response.error) || "The extension did not answer."));
        } else {
          resolve(response);
        }
      });
    });
  }

  function textElement(tag, className, text) {
    const element = document.createElement(tag);
    element.className = className;
    element.textContent = text;
    return element;
  }

  // Drawn with createElementNS: Gemini's Trusted Types forbid markup strings.
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    code: ["M5.5 4.5L2 8l3.5 3.5", "M10.5 4.5L14 8l-3.5 3.5"],
    undo: ["M5.5 3L2.5 6l3 3", "M2.5 6h7a3.5 3.5 0 0 1 0 7H6"],
    chevron: ["M4 6l4 4 4-4"],
    attach: ["M8 3v10", "M3 8h10"],
  };

  function svgElement(tag, attributes) {
    const element = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([name, value]) => element.setAttribute(name, value));
    return element;
  }

  function createIcon(name) {
    const svg = svgElement("svg", { viewBox: "0 0 16 16", "aria-hidden": "true", class: "ce-icon" });
    ICONS[name].forEach((d) => svg.append(svgElement("path", { d })));
    return svg;
  }

  // Same drawing as icons/icon.svg, in two parts so that content.css can make it wink.
  function createLogo() {
    const svg = svgElement("svg", { viewBox: "0 0 16 16", "aria-hidden": "true", class: "ce-logo" });
    svg.append(
      svgElement("rect", { width: "16", height: "16", rx: "3.6", fill: "#1a6ff0" }),
      svgElement("rect", { x: "2.5", y: "3.5", width: "11", height: "9", rx: "1.4", fill: "#fff" }),
      ...[["ce-logo-eye", "M4.8 6.1L6.8 8l-2 1.9"], ["ce-logo-line", "M8.3 10.1h2.9"]].map(([name, d]) => svgElement("path", {
        d, class: name,
        fill: "none", stroke: "#1a6ff0", "stroke-width": "1.2",
        "stroke-linecap": "round", "stroke-linejoin": "round",
      })),
    );
    return svg;
  }

  function createIconButton(icon, label) {
    const button = document.createElement("button");
    button.className = "ce-bridge-icon-btn";
    button.type = "button";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.append(createIcon(icon));
    return button;
  }

  globalThis.CodeExecUi = {
    askBackground,
    createIcon,
    createIconButton,
    createLogo,
    textElement,
  };
})();
