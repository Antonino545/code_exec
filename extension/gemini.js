(() => {
  const COMPOSER_SELECTORS = [
    "rich-textarea [contenteditable='true']",
    "div.ql-editor[contenteditable='true']",
    "[role='textbox'][contenteditable='true']",
  ];
  const SKILL_MENTION = "@code-exec ";
  const SEND_LABEL_RE = /\b(send|invia|submit)\b/i;

  function isVisible(element) {
    return !element.getClientRects || element.getClientRects().length > 0;
  }

  function findComposer(doc) {
    for (const selector of COMPOSER_SELECTORS) {
      const composer = doc.querySelector(selector);
      if (composer && isVisible(composer)) return composer;
    }
    return null;
  }

  function findSendButton(doc) {
    return Array.from(doc.querySelectorAll("button")).find((button) => {
      if (!isVisible(button) || button.disabled || button.getAttribute("aria-disabled") === "true") {
        return false;
      }
      const label = [
        button.getAttribute("aria-label"),
        button.getAttribute("mattooltip"),
        button.getAttribute("title"),
        button.dataset && button.dataset.testId,
        button.className,
      ].filter(Boolean).join(" ");
      return button.classList.contains("send-button") ||
        /send-button/i.test(label) ||
        SEND_LABEL_RE.test(label);
    }) || null;
  }

  function composerText(composer) {
    return (composer.textContent || composer.innerText || "").replace(/\r\n?/g, "\n");
  }

  function dispatchInput(composer, doc, text) {
    const InputEventConstructor = doc.defaultView && doc.defaultView.InputEvent;
    const EventConstructor = doc.defaultView && doc.defaultView.Event;
    if (InputEventConstructor) {
      composer.dispatchEvent(new InputEventConstructor("input", {
        bubbles: true,
        inputType: "insertText",
        data: text,
      }));
    } else if (EventConstructor) {
      composer.dispatchEvent(new EventConstructor("input", { bubbles: true }));
    }
  }

  // The editor keeps each line in its own element, so line breaks are missing from its text,
  // and shows "@code-exec" as a skill, without the "@".
  function hasText(composer, text) {
    const squash = (value) => value.replace(/[\s\uFEFF@]+/g, "");
    return squash(composerText(composer)) === squash(text);
  }

  // Gives the text to the editor in one step. Typing it with execCommand lays out the page
  // again for every line, which freezes Gemini for a second or more on a long output.
  function pasteText(composer, doc, text) {
    const { ClipboardEvent, DataTransfer } = doc.defaultView || {};
    if (!ClipboardEvent || !DataTransfer) return false;
    try {
      const data = new DataTransfer();
      data.setData("text/plain", text);
      const event = new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true });
      composer.dispatchEvent(event);
      return event.defaultPrevented; // The editor handled it.
    } catch (_) {
      return false;
    }
  }

  // Gemini adds the pasted text a moment later (about 0.1 s). Writing it again before that
  // would put it in the message twice.
  function waitForPaste(composer, text) {
    return new Promise((resolve) => {
      const startedAt = Date.now();
      let arrivedAt = 0;
      const check = () => {
        const now = Date.now();
        if (!arrivedAt && composerText(composer).trim()) arrivedAt = now;
        // Once it is there, allow a little more for the editor to finish.
        if (hasText(composer, text) || (arrivedAt ? now - arrivedAt > 300 : now - startedAt > 2000)) resolve();
        else setTimeout(check, 10);
      };
      check();
    });
  }

  async function insertText(composer, doc, text) {
    composer.focus();
    if (pasteText(composer, doc, text)) {
      await waitForPaste(composer, text);
    } else if (typeof doc.execCommand === "function") {
      try {
        doc.execCommand("insertText", false, text);
      } catch (_) {
        // The fallback below writes the text.
      }
    }
    if (!hasText(composer, text)) {
      composer.textContent = text;
      dispatchInput(composer, doc, text);
    }
    return hasText(composer, text);
  }

  function waitForSendButton(doc, timeoutMs = 800) {
    return new Promise((resolve) => {
      const deadline = Date.now() + timeoutMs;
      const check = () => {
        const button = findSendButton(doc);
        if (button || Date.now() >= deadline) {
          resolve(button);
        } else {
          setTimeout(check, 50);
        }
      };
      check();
    });
  }

  function findTextFileInput(doc) {
    return Array.from(doc.querySelectorAll("input[type='file']")).find((input) => {
      const accept = (input.accept || "").toLowerCase();
      return /\.md\b|\.txt\b/.test(accept) && !/image\/|video\//.test(accept);
    }) || null;
  }

  function prepareTextFileAttachment(filename, contents, doc) {
    const input = findTextFileInput(doc);
    const FileConstructor = doc.defaultView && doc.defaultView.File;
    const DataTransferConstructor = doc.defaultView && doc.defaultView.DataTransfer;
    const EventConstructor = doc.defaultView && doc.defaultView.Event;
    if (!input || !FileConstructor || !DataTransferConstructor || !EventConstructor) {
      return { ok: false, message: "Gemini's file input is unavailable." };
    }
    if (input.files && input.files.length) {
      return { ok: false, message: "Gemini already has a file attachment in the composer." };
    }

    try {
      const file = new FileConstructor([contents], filename, { type: "text/markdown" });
      const transfer = new DataTransferConstructor();
      transfer.items.add(file);
      input.files = transfer.files;
      if (!input.files || input.files.length !== 1 || input.files[0].name !== filename) {
        return { ok: false, message: "The browser rejected the attachment." };
      }
      input.dispatchEvent(new EventConstructor("change", { bubbles: true }));
      // Gemini keeps its own copy. Free the input so a later attachment is not refused.
      setTimeout(() => { input.value = ""; }, 1500);
    } catch (error) {
      return { ok: false, message: "Could not prepare the attachment: " + error.message };
    }
    return { ok: true, input };
  }

  async function sendToGemini(text, doc = document) {
    if (!text || !text.trim()) {
      return { sent: false, message: "There is no output to send." };
    }

    const composer = findComposer(doc);
    if (!composer) {
      return { sent: false, message: "Gemini composer not found. Open a chat and try again." };
    }
    if (composerText(composer).trim()) {
      return {
        sent: false,
        message: "The composer already contains a draft. Send or clear it before replacing it.",
      };
    }
    if (!(await insertText(composer, doc, text))) {
      return { sent: false, message: "Could not insert output into the Gemini composer." };
    }

    const sendButton = await waitForSendButton(doc);
    if (!sendButton) {
      return {
        sent: false,
        inserted: true,
        message: "Output inserted, but Gemini's Send button is unavailable.",
      };
    }

    sendButton.click();
    return { sent: true, message: "Output sent to Gemini." };
  }

  async function sendFileToGemini(filename, contents, doc = document) {
    if (!contents) {
      return { sent: false, message: "The FETCH file is empty." };
    }

    const composer = findComposer(doc);
    if (!composer) {
      return { sent: false, message: "Gemini composer not found. Open a chat and try again." };
    }
    if (composerText(composer).trim()) {
      return {
        sent: false,
        message: "The composer already contains a draft. Send or clear it before replacing it.",
      };
    }

    const attachment = prepareTextFileAttachment(filename, contents, doc);
    if (!attachment.ok) return { sent: false, message: attachment.message + " No text was sent." };

    const prompt = "I've attached " + filename + " with the FETCH result. Continue using the file contents.";
    if (!(await insertText(composer, doc, prompt))) {
      return {
        sent: false,
        attached: true,
        message: "File attached, but the message could not be added to the composer.",
      };
    }

    const sendButton = await waitForSendButton(doc, 10000);
    if (!sendButton) {
      return {
        sent: false,
        attached: true,
        message: "File attached and message ready, but Gemini's Send button is unavailable.",
      };
    }

    sendButton.click();
    return { sent: true, attached: true, message: "File attached and sent to Gemini." };
  }

  function placeCaret(composer, doc, atStart) {
    const selection = doc.defaultView && doc.defaultView.getSelection && doc.defaultView.getSelection();
    if (!selection || typeof doc.createRange !== "function") return false;
    const range = doc.createRange();
    range.selectNodeContents(composer);
    range.collapse(atStart);
    selection.removeAllRanges();
    selection.addRange(range);
    return true;
  }

  // Puts "@code-exec " at the start of the composer and keeps any existing draft.
  function insertSkillMention(doc = document) {
    const composer = findComposer(doc);
    if (!composer) {
      return { inserted: false, message: "Gemini composer not found. Open a chat and try again." };
    }
    composer.focus();
    // Gemini turns the text into a skill chip: "\uFEFFcode-exec\uFEFF ", without the "@".
    const hasMention = () => /^\s*(?:@|\uFEFF)code-exec(?![\w-])/.test(composerText(composer));
    if (!hasMention()) {
      const isEmpty = !composerText(composer).trim();
      const caretReady = placeCaret(composer, doc, true);
      if ((isEmpty || caretReady) && typeof doc.execCommand === "function") {
        try {
          doc.execCommand("insertText", false, SKILL_MENTION);
        } catch (_) {
          // The empty-composer fallback below handles browsers without execCommand.
        }
      }
      if (!hasMention() && isEmpty) {
        composer.textContent = SKILL_MENTION;
        dispatchInput(composer, doc, SKILL_MENTION);
      }
      if (!hasMention()) {
        return { inserted: false, message: "Could not add @code-exec. Type it at the start of your message." };
      }
    }
    placeCaret(composer, doc, false);
    return { inserted: true, message: "@code-exec is at the start of the draft." };
  }

  function attachProjectContext(filename, contents, doc = document) {
    if (!contents || !contents.trim()) {
      return { attached: false, message: "The project context bundle is empty." };
    }
    if (!findComposer(doc)) {
      return { attached: false, message: "Gemini composer not found. Open a chat and try again." };
    }

    const attachment = prepareTextFileAttachment(filename, contents, doc);
    if (!attachment.ok) return { attached: false, message: attachment.message };
    const mention = insertSkillMention(doc);
    return {
      attached: true,
      inserted: mention.inserted,
      message: mention.inserted
        ? "Project context and @code-exec added to the draft."
        : "Project context attached. " + mention.message,
    };
  }

  const api = { sendToGemini, sendFileToGemini, insertSkillMention, attachProjectContext };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    globalThis.CodeExecGemini = api;
  }
})();
