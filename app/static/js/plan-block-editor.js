/*
 * Plan block editor — a lightweight, Notion-like block editor for a project plan.
 *
 * The plan is still stored as Markdown in the database (Project.long_goal), so the
 * timeline steps, "download markdown", archived sections and AI planning keep working.
 * This editor only changes how that Markdown is *edited*: it parses the Markdown into
 * blocks, renders them as always-editable rows (no edit/read-only switch), lets the
 * user reorder them by dragging, and serializes back to Markdown on every change so
 * the change can be autosaved.
 *
 * Inline emphasis (**bold**, _italic_, `code`, links) is kept as raw Markdown inside a
 * block so nothing is ever lost on a round-trip; the block *type* (heading, list, to-do,
 * quote, divider) is what gets rendered structurally.
 */
(() => {
    "use strict";

    const LIST_TYPES = ["bulleted", "numbered", "todo"];
    const INDENT = "  "; // two spaces per nesting level (round-trips with parse below)
    const MAX_LEVEL = 6;

    let uidCounter = 0;
    const uid = () => `b${Date.now().toString(36)}${(uidCounter += 1).toString(36)}`;

    const isListType = (type) => LIST_TYPES.includes(type);
    const isHeadingType = (type) => /^h[1-3]$/.test(type || "");

    // The same tag as the server paints into a rendered plan (app/markdown_utils.py):
    // it starts with a letter and may not follow a word character, so "C#" is not
    // one. Spelled with Unicode properties rather than \w, which in JavaScript is
    // ASCII and would cut "#dom-i-ogród" short; the leading character is captured
    // rather than looked behind, which older Safari would not run.
    const TAG_RE = /(^|[^\p{L}\p{N}_#(])#(\p{L}[\p{L}\p{N}_-]*)/gu;

    const tagsIn = (text) => {
        const found = [];
        TAG_RE.lastIndex = 0;
        let match;
        while ((match = TAG_RE.exec(text || "")) !== null) {
            found.push({ name: match[2], start: match.index + match[1].length });
        }
        return found;
    };

    const appendTagged = (parent, text, paint) => {
        const tags = paint ? tagsIn(text) : [];
        let index = 0;
        tags.forEach((tag) => {
            if (tag.start > index) {
                parent.appendChild(document.createTextNode(text.slice(index, tag.start)));
            }
            const span = document.createElement("span");
            span.className = "plan-tag";
            span.textContent = `#${tag.name}`;
            parent.appendChild(span);
            index = tag.start + tag.name.length + 1;
        });
        if (index < text.length) {
            parent.appendChild(document.createTextNode(text.slice(index)));
        }
    };

    // Inline Markdown, painted the way the server renders it. Each rule says how
    // many characters its opening and closing markers take, so the markers can be
    // dimmed rather than hidden. Written without lookbehind, which older Safari
    // would not run; the underscore rule captures the character before instead.
    const INLINE_RULES = [
        { kind: "code", re: /`[^`\n]+`/, open: () => 1, close: () => 1, nested: false },
        { kind: "link", re: /\[[^\]\n]+\]\([^)\s]+\)/, open: () => 1, close: (run) => run.length - run.indexOf("]("), nested: true },
        { kind: "bold", re: /\*\*(?![\s*])[^\n]+?\*\*|__(?![\s_])[^\n]+?__/, open: () => 2, close: () => 2, nested: true },
        { kind: "strike", re: /~~(?!~)[^\n]+?~~/, open: () => 2, close: () => 2, nested: true },
        { kind: "italic", re: /\*(?![\s*])[^*\n]+\*/, open: () => 1, close: () => 1, nested: true },
        { kind: "italic", re: /(^|[^\p{L}\p{N}_])_(?![\s_])[^_\n]+_(?![\p{L}\p{N}_])/u, lead: true, open: () => 1, close: () => 1, nested: true },
    ];

    // The earliest run in the text; on a tie the rule listed first wins, which is
    // what keeps "**bold**" from being read as an italic "*".
    const findInline = (text) => {
        let best = null;
        INLINE_RULES.forEach((rule) => {
            const match = rule.re.exec(text || "");
            if (!match) return;
            const start = match.index + (rule.lead ? match[1].length : 0);
            if (!best || start < best.start) {
                best = { rule, start, end: match.index + match[0].length };
            }
        });
        return best;
    };

    const appendMarker = (parent, text) => {
        const span = document.createElement("span");
        span.className = "pbe-md-mark";
        span.textContent = text;
        parent.appendChild(span);
    };

    const appendInline = (parent, text, paint) => {
        let rest = text;
        while (rest) {
            const run = findInline(rest);
            if (!run) {
                appendTagged(parent, rest, paint);
                return;
            }
            appendTagged(parent, rest.slice(0, run.start), paint);
            const whole = rest.slice(run.start, run.end);
            const open = run.rule.open(whole);
            const close = run.rule.close(whole);
            const inner = whole.slice(open, whole.length - close);
            const span = document.createElement("span");
            span.className = `pbe-md pbe-md-${run.rule.kind}`;
            appendMarker(span, whole.slice(0, open));
            if (run.rule.nested) {
                appendInline(span, inner, paint);
            } else {
                span.appendChild(document.createTextNode(inner));
            }
            appendMarker(span, whole.slice(whole.length - close));
            parent.appendChild(span);
            rest = rest.slice(run.end);
        }
    };

    const needsPainting = (text, paint) => findInline(text) !== null || (paint && tagsIn(text).length > 0);

    /**
     * Paint the inline Markdown and the tags in one line of plain text.
     *
     * Both are characters in the plan, never a node: this only wraps what is
     * already there, markers included, so el.textContent still reads back the
     * block's text exactly and the Markdown round-trip is untouched.
     *
     * ``paint`` is false for everything but a list item, because that is where a
     * tag counts - the tag list reads list items only, and a "#word" painted in a
     * paragraph would promise to show up there and then not.
     */
    const renderInlineText = (el, text, paint) => {
        text = text || "";
        if (!needsPainting(text, paint)) {
            el.textContent = text;
            return;
        }
        const fragment = document.createDocumentFragment();
        appendInline(fragment, text, paint);
        el.replaceChildren(fragment);
    };
    const indentLevel = (spaces) => Math.min(Math.floor(spaces.replace(/\t/g, "  ").length / 2), MAX_LEVEL);

    // --- Markdown -> blocks ------------------------------------------------

    const parseMarkdown = (markdown) => {
        const blocks = [];
        let paragraph = null;

        const flushParagraph = () => {
            if (paragraph !== null) {
                blocks.push({ type: "paragraph", text: paragraph, level: 0 });
                paragraph = null;
            }
        };

        const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
        for (const line of lines) {
            if (!line.trim()) {
                flushParagraph();
                continue;
            }

            let match;
            if ((match = line.match(/^(#{1,6})\s+(.*)$/))) {
                flushParagraph();
                blocks.push({ type: `h${Math.min(match[1].length, 3)}`, text: match[2].trim(), level: 0 });
            } else if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
                flushParagraph();
                blocks.push({ type: "divider", text: "", level: 0 });
            } else if ((match = line.match(/^(\s*)[-*+]\s+\[([ xX])\]\s+(.*)$/))) {
                flushParagraph();
                blocks.push({ type: "todo", text: match[3], checked: /x/i.test(match[2]), level: indentLevel(match[1]) });
            } else if ((match = line.match(/^(\s*)[-*+]\s+(.*)$/))) {
                flushParagraph();
                blocks.push({ type: "bulleted", text: match[2], level: indentLevel(match[1]) });
            } else if ((match = line.match(/^(\s*)\d+\.\s+(.*)$/))) {
                flushParagraph();
                blocks.push({ type: "numbered", text: match[2], level: indentLevel(match[1]) });
            } else if ((match = line.match(/^>\s?(.*)$/))) {
                flushParagraph();
                blocks.push({ type: "quote", text: match[1], level: 0 });
            } else {
                paragraph = paragraph === null ? line : `${paragraph}\n${line}`;
            }
        }
        flushParagraph();

        if (!blocks.length) {
            blocks.push({ type: "paragraph", text: "", level: 0 });
        }
        blocks.forEach((block) => {
            block.id = uid();
            if (typeof block.level !== "number") block.level = 0;
        });
        return blocks;
    };

    // --- blocks -> Markdown ------------------------------------------------

    const serializeBlocks = (blocks) => {
        const out = [];
        let previous = null;
        let numberedCounters = {};

        blocks.forEach((block) => {
            const sameListRun = previous && previous.type === block.type && isListType(block.type);
            if (previous && !sameListRun) {
                out.push("");
                numberedCounters = {};
            }

            const indent = isListType(block.type) ? INDENT.repeat(block.level || 0) : "";
            const text = block.text || "";

            switch (block.type) {
                case "h1": out.push(`# ${text}`); break;
                case "h2": out.push(`## ${text}`); break;
                case "h3": out.push(`### ${text}`); break;
                case "bulleted": out.push(`${indent}- ${text}`); break;
                case "todo": out.push(`${indent}- [${block.checked ? "x" : " "}] ${text}`); break;
                case "numbered": {
                    const level = block.level || 0;
                    Object.keys(numberedCounters).forEach((key) => {
                        if (Number(key) > level) delete numberedCounters[key];
                    });
                    numberedCounters[level] = (numberedCounters[level] || 0) + 1;
                    out.push(`${indent}${numberedCounters[level]}. ${text}`);
                    break;
                }
                case "quote": out.push(text.split("\n").map((part) => `> ${part}`).join("\n")); break;
                case "divider": out.push("---"); break;
                default: out.push(text);
            }
            previous = block;
        });

        // No trailing newline: the server strips it, so matching here keeps the
        // hidden textarea equal to the saved value (no phantom "unsaved changes").
        return out.join("\n").replace(/\n{3,}/g, "\n\n").trim();
    };

    // --- caret helpers -----------------------------------------------------

    const getCaretOffset = (el) => {
        const selection = window.getSelection();
        if (!selection || !selection.rangeCount) return null;
        const range = selection.getRangeAt(0);
        if (!el.contains(range.startContainer)) return null;
        const pre = range.cloneRange();
        pre.selectNodeContents(el);
        pre.setEnd(range.startContainer, range.startOffset);
        return pre.toString().length;
    };

    // Walks the text nodes rather than assuming the block is one: a painted tag
    // puts a <span> in the middle of the line, and an offset inside or after it
    // has to land in the right node.
    const setCaretOffset = (el, offset) => {
        el.focus();
        const selection = window.getSelection();
        const range = document.createRange();
        const target = Math.max(0, Math.min(offset, el.textContent.length));

        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let seen = 0;
        let node = walker.nextNode();
        while (node) {
            if (target <= seen + node.length) {
                range.setStart(node, target - seen);
                range.collapse(true);
                selection.removeAllRanges();
                selection.addRange(range);
                return;
            }
            seen += node.length;
            node = walker.nextNode();
        }

        // An empty block has no text node to put the caret in.
        range.selectNodeContents(el);
        range.collapse(true);
        selection.removeAllRanges();
        selection.addRange(range);
    };

    /**
     * Jump to an element, without the animation.
     *
     * Bootstrap sets scroll-behavior: smooth on the document, and a smooth scroll
     * is animated - which means it does not happen at all while the page is
     * hidden (a link opened in a background tab), leaving the reader at the top
     * when they come to look. Turning the property off around the call lands them
     * on the line instead, and does not need the newer "instant" behaviour value.
     */
    const scrollToElement = (el) => {
        const root = document.documentElement;
        const previous = root.style.scrollBehavior;
        root.style.scrollBehavior = "auto";
        el.scrollIntoView({ block: "center" });
        root.style.scrollBehavior = previous;
    };

    // --- editor ------------------------------------------------------------

    const placeholderFor = (block, isOnlyBlock) => {
        switch (block.type) {
            case "h1": return "Heading 1";
            case "h2": return "Heading 2";
            case "h3": return "Heading 3";
            case "todo": return "To-do";
            case "bulleted":
            case "numbered": return "List item";
            case "quote": return "Quote";
            default: return isOnlyBlock ? "Write your plan, or press \"/\" for commands…" : "Type \"/\" for commands…";
        }
    };

    const SLASH_COMMANDS = [
        { key: "text", label: "Text", hint: "Plain paragraph", apply: (b) => { b.type = "paragraph"; } },
        { key: "h1", label: "Heading 1", hint: "Big section — a timeline step", apply: (b) => { b.type = "h1"; } },
        { key: "h2", label: "Heading 2", hint: "Medium heading", apply: (b) => { b.type = "h2"; } },
        { key: "h3", label: "Heading 3", hint: "Small heading", apply: (b) => { b.type = "h3"; } },
        { key: "todo", label: "To-do list", hint: "Track tasks with a checkbox", apply: (b) => { b.type = "todo"; b.checked = false; } },
        { key: "bulleted", label: "Bulleted list", hint: "Simple bullet point", apply: (b) => { b.type = "bulleted"; } },
        { key: "numbered", label: "Numbered list", hint: "Ordered list", apply: (b) => { b.type = "numbered"; } },
        { key: "quote", label: "Quote", hint: "Capture a quote", apply: (b) => { b.type = "quote"; } },
        { key: "divider", label: "Divider", hint: "Visual separator", divider: true },
    ];

    class PlanBlockEditor {
        constructor(container, options = {}) {
            this.container = container;
            this.options = options;
            this.onSaveMarkdown = options.onSave || (async () => true);
            this.onChange = options.onChange || (() => {});
            this.onStatus = options.onStatus || (() => {});
            this.saveDelay = options.saveDelay || 800;

            this.blocks = parseMarkdown(options.initialMarkdown || "");
            this.saveTimer = null;
            this.saving = false;
            this.dirty = false;
            this.slash = null;
            this.drag = null;
            this.blockMenuFor = null;
            this.selectedIds = [];
            this.undoStack = [];
            this.redoStack = [];
            this._lastGroup = null;
            this._lastCommitTime = 0;

            this.supportsPlaintextOnly = this._detectPlaintextOnly();
            // A touch screen as the main pointer (phones, tablets): the editor then
            // places the caret on a tap anywhere in a row, shows its handles, and
            // brings up the toolbar above the on-screen keyboard. A mouse or a
            // trackpad on the same device still gets the desktop behaviour per
            // gesture, since every pointer handler checks the pointer's own type.
            this.touchQuery = window.matchMedia ? window.matchMedia("(pointer: coarse)") : null;
            this._lastPointerType = "mouse";
            this.touchbar = null;

            this.root = document.createElement("div");
            this.root.className = "pbe";
            this.list = document.createElement("div");
            this.list.className = "pbe-list";
            this.root.appendChild(this.list);
            this.menu = document.createElement("div");
            this.menu.className = "pbe-slash-menu d-none";
            this.root.appendChild(this.menu);
            this.blockMenu = document.createElement("div");
            this.blockMenu.className = "pbe-block-menu d-none";
            this.root.appendChild(this.blockMenu);
            container.appendChild(this.root);

            this._bind();
            this.renderAll();
            this.undoStack = [this._snapshot()];
        }

        _detectPlaintextOnly() {
            const probe = document.createElement("div");
            probe.contentEditable = "plaintext-only";
            return probe.contentEditable === "plaintext-only";
        }

        _bind() {
            this._onInput = this._onInput.bind(this);
            this._onKeydown = this._onKeydown.bind(this);
            this._onFocusIn = this._onFocusIn.bind(this);
            this._onFocusOut = this._onFocusOut.bind(this);
            this._onClick = this._onClick.bind(this);
            this._onChange = this._onChange.bind(this);
            this._onPaste = this._onPaste.bind(this);
            this._onPointerDown = this._onPointerDown.bind(this);
            this._onBeforeInput = this._onBeforeInput.bind(this);
            // Once a handle has been held long enough to drag, the finger moving
            // must drag the block rather than scroll the page. Only a non-passive
            // touchmove can say so; the handle lets the page pan until then. It is
            // bound to each handle (in _createBlockEl), never to the whole list: a
            // blocking touch listener makes the browser wait for the page before
            // every scroll that starts over it, and the plan is most of the page.
            this._onTouchMove = (event) => {
                if (this._touchDragArmed) event.preventDefault();
            };
            this._onViewportResize = () => this._positionTouchbar(true);
            this._onViewportScroll = () => {
                // One reposition per frame, and no scrolling of the page from
                // here: the reader is the one scrolling.
                if (this._touchbarFrame) return;
                this._touchbarFrame = window.requestAnimationFrame(() => {
                    this._touchbarFrame = null;
                    this._positionTouchbar(false);
                });
            };

            this.list.addEventListener("beforeinput", this._onBeforeInput);
            this.list.addEventListener("input", this._onInput);
            this.list.addEventListener("keydown", this._onKeydown);
            this.list.addEventListener("focusin", this._onFocusIn);
            this.list.addEventListener("focusout", this._onFocusOut);
            this.list.addEventListener("click", this._onClick);
            this.list.addEventListener("change", this._onChange);
            this.list.addEventListener("paste", this._onPaste);
            this.list.addEventListener("pointerdown", this._onPointerDown);

            // Menus keep the caret in place (mousedown default would blur it) and act on
            // click. stopPropagation keeps these in-editor clicks from reaching page-level
            // handlers (e.g. the project's unsaved-changes navigation guard) — especially
            // since acting on a menu item detaches it from the DOM before the click bubbles.
            this.menu.addEventListener("mousedown", (event) => event.preventDefault());
            this.menu.addEventListener("click", (event) => {
                event.stopPropagation();
                const item = event.target.closest(".pbe-slash-item");
                if (!item || !this.slash) return;
                const command = SLASH_COMMANDS.find((cmd) => cmd.key === item.dataset.key);
                if (command) this._applySlashCommand(command);
            });
            this.blockMenu.addEventListener("mousedown", (event) => event.preventDefault());
            this.blockMenu.addEventListener("click", (event) => {
                event.stopPropagation();
                this._onBlockMenuClick(event);
            });

            this._onDocPointerDown = (event) => {
                if (this.blockMenu.classList.contains("d-none")) return;
                if (this.blockMenu.contains(event.target)) return;
                if (event.target.closest && event.target.closest(".pbe-handle, .pbe-touchbar")) return;
                this._closeBlockMenu();
            };
            document.addEventListener("pointerdown", this._onDocPointerDown, true);

            // Multi-block selection: copy/cut whole ranges, and delete them. These live
            // on the document because a block selection has no focused contenteditable.
            this._onCopy = (event) => {
                if (!this.selectedIds.length) return;
                event.preventDefault();
                event.clipboardData.setData("text/plain", this._selectedMarkdown());
            };
            this._onCut = (event) => {
                if (!this.selectedIds.length) return;
                event.preventDefault();
                event.clipboardData.setData("text/plain", this._selectedMarkdown());
                this._deleteSelected();
            };
            this._onDocKeydown = (event) => {
                const target = event.target;
                const inEditor = target && target.closest && target.closest(".pbe") === this.root;
                if (!inEditor && !this.selectedIds.length) return;

                // Undo / redo for structural changes (reorder, type, delete…) and text.
                // renderAll() wipes the browser's native per-field undo, so the editor
                // owns a single consistent history instead.
                const mod = event.ctrlKey || event.metaKey;
                const key = event.key.toLowerCase();
                if (mod && key === "z" && !event.shiftKey) { event.preventDefault(); this.undo(); return; }
                if (mod && (key === "y" || (key === "z" && event.shiftKey))) { event.preventDefault(); this.redo(); return; }

                if (!this.selectedIds.length) return;
                if (event.key === "Escape") {
                    this._clearBlockSelection();
                } else if (event.key === "Delete" || event.key === "Backspace") {
                    event.preventDefault();
                    this._deleteSelected();
                }
            };
            document.addEventListener("copy", this._onCopy);
            document.addEventListener("cut", this._onCut);
            document.addEventListener("keydown", this._onDocKeydown);
            // The toolbar rides on top of the on-screen keyboard, whose height only
            // the visual viewport knows.
            window.visualViewport?.addEventListener("resize", this._onViewportResize);
            window.visualViewport?.addEventListener("scroll", this._onViewportScroll, { passive: true });
            // Note: persisting on page unload is the host's responsibility (it can
            // use a keepalive request that survives the page being torn down).
        }

        destroy() {
            this.flush();
            this.list.removeEventListener("input", this._onInput);
            this.list.removeEventListener("keydown", this._onKeydown);
            this.list.removeEventListener("focusin", this._onFocusIn);
            this.list.removeEventListener("focusout", this._onFocusOut);
            this.list.removeEventListener("click", this._onClick);
            this.list.removeEventListener("change", this._onChange);
            this.list.removeEventListener("paste", this._onPaste);
            this.list.removeEventListener("pointerdown", this._onPointerDown);
            this.list.removeEventListener("beforeinput", this._onBeforeInput);
            window.visualViewport?.removeEventListener("resize", this._onViewportResize);
            window.visualViewport?.removeEventListener("scroll", this._onViewportScroll);
            this.touchbar?.remove();
            document.body.classList.remove("pbe-touchbar-open");
            document.removeEventListener("pointerdown", this._onDocPointerDown, true);
            document.removeEventListener("copy", this._onCopy);
            document.removeEventListener("cut", this._onCut);
            document.removeEventListener("keydown", this._onDocKeydown);
            this.root.remove();
        }

        // --- model helpers ---

        indexOf(id) { return this.blocks.findIndex((block) => block.id === id); }
        byId(id) { return this.blocks.find((block) => block.id === id); }

        blockFromEvent(event) {
            const el = event.target.closest(".pbe-block");
            if (!el) return null;
            const block = this.byId(el.dataset.id);
            if (!block) return null;
            return { el, block, content: el.querySelector(".pbe-content") };
        }

        // --- rendering ---

        // Ordered-list numbers, computed the same way serialize resets runs, so the
        // number a user sees matches the "N." written into the saved Markdown.
        _computeNumbers() {
            const map = new Map();
            let previous = null;
            let counters = {};
            this.blocks.forEach((block) => {
                const sameRun = previous && previous.type === block.type && isListType(block.type);
                if (previous && !sameRun) counters = {};
                if (block.type === "numbered") {
                    const level = block.level || 0;
                    Object.keys(counters).forEach((key) => { if (Number(key) > level) delete counters[key]; });
                    counters[level] = (counters[level] || 0) + 1;
                    map.set(block.id, counters[level]);
                }
                previous = block;
            });
            return map;
        }

        renderAll() {
            const activeEl = document.activeElement;
            const activeId = activeEl && activeEl.closest ? activeEl.closest(".pbe-block")?.dataset.id : null;
            const activeOffset = activeId ? getCaretOffset(this.list.querySelector(`[data-id="${activeId}"] .pbe-content`)) : null;

            if (this.blockMenu) this._closeBlockMenu();

            const numbers = this._computeNumbers();
            const onlyBlock = this.blocks.length === 1;
            const hasHeadings = this.blocks.some((block) => block.type === "h1");
            const canArchive = typeof this.options.onArchiveSection === "function";

            this.list.innerHTML = "";
            // With top-level headings, mirror the timeline "section card" look used
            // across the app; otherwise fall back to a plain stack of blocks.
            this.list.className = hasHeadings ? "pbe-list project-section-markdown" : "pbe-list pbe-flat";

            if (!hasHeadings) {
                const fragment = document.createDocumentFragment();
                this.blocks.forEach((block) => fragment.appendChild(this._createBlockEl(block, numbers, onlyBlock)));
                this.list.appendChild(fragment);
            } else {
                let preface = null;
                let card = null;
                let hasSection = false;
                let sectionIndex = -1;
                let archivableIndex = 0;
                const miniFor = this._matchMiniProjects();
                this.blocks.forEach((block) => {
                    if (block.type === "h1") {
                        sectionIndex += 1;
                        const section = document.createElement("section");
                        section.className = `project-markdown-section project-markdown-section-tone-${(sectionIndex % 6) + 1}`;
                        const step = document.createElement("div");
                        step.className = "project-markdown-step";
                        step.setAttribute("aria-hidden", "true");
                        card = document.createElement("div");
                        card.className = "project-markdown-section-card";
                        card.appendChild(this._createBlockEl(block, numbers, onlyBlock));
                        const miniProject = miniFor.get(block.id);
                        if (miniProject) {
                            card.appendChild(this._createMiniProjectBar(miniProject));
                            section.classList.add("is-mini-project");
                        }
                        section.append(step, card);
                        // The archive endpoint only counts "# " headings that have text,
                        // so only titled sections get an archive button and its index
                        // matches the server's section numbering. Appended to the section
                        // (not the card) so it doesn't disturb block spacing inside the card.
                        if (canArchive && block.text.trim() !== "") {
                            const archiveBtn = document.createElement("button");
                            archiveBtn.type = "button";
                            archiveBtn.className = "project-section-archive-button";
                            archiveBtn.dataset.archiveSection = String(archivableIndex);
                            archiveBtn.title = "Archive section";
                            archiveBtn.setAttribute("aria-label", "Archive section");
                            archiveBtn.innerHTML = "<i class=\"fa-solid fa-box-archive\" aria-hidden=\"true\"></i>";
                            section.appendChild(archiveBtn);
                            archivableIndex += 1;
                        }
                        this.list.appendChild(section);
                        hasSection = true;
                    } else if (hasSection) {
                        card.appendChild(this._createBlockEl(block, numbers, onlyBlock));
                    } else {
                        if (!preface) {
                            preface = document.createElement("div");
                            preface.className = "project-section-preface";
                            this.list.appendChild(preface);
                        }
                        preface.appendChild(this._createBlockEl(block, numbers, onlyBlock));
                    }
                });
            }

            if (activeId != null && activeOffset != null) {
                this.focusBlock(activeId, activeOffset);
            }
            if (this.selectedIds && this.selectedIds.length) {
                this._paintSelection();
            }
        }

        /*
         * New plan mode: which section heading shows which mini-project's strip.
         *
         * The server ties a mini-project to its section the same way
         * (app/projects/mini_projects.py, ``sync_mini_projects``): by title, else by
         * position for a section renamed where it stands. Every titled section but
         * the last is a mini-project; one the server has not seen yet (typed since
         * the last save) gets its strip after the save answers.
         */
        _matchMiniProjects() {
            const found = new Map();
            const minis = this.options.miniProjects || [];
            if (!minis.length) return found;
            const titled = this.blocks.filter((block) => block.type === "h1" && block.text.trim() !== "");
            const sections = titled.slice(0, -1);
            const used = new Set();
            sections.forEach((block) => {
                const title = block.text.trim();
                const mini = minis.find((entry) => !used.has(entry.id) && entry.title === title);
                if (mini) { found.set(block.id, mini); used.add(mini.id); }
            });
            sections.forEach((block, index) => {
                if (found.has(block.id)) return;
                const mini = minis.find((entry) => !used.has(entry.id) && entry.position === index);
                if (mini) { found.set(block.id, mini); used.add(mini.id); }
            });
            return found;
        }

        setMiniProjects(list) {
            this.options.miniProjects = Array.isArray(list) ? list : [];
            this.renderAll();
        }

        _changeMiniProject(mini, fields) {
            if (typeof this.options.onMiniProjectChange !== "function") return;
            Promise.resolve(this.options.onMiniProjectChange(mini.id, fields)).then((list) => {
                if (Array.isArray(list)) this.setMiniProjects(list);
            });
        }

        /*
         * The strip under a mini-project's heading: deadline, how long it has
         * been open, and its sessions done out of needed. Not a block - it is
         * not part of the Markdown and never round-trips through it.
         */
        _createMiniProjectBar(mini) {
            const bar = document.createElement("div");
            bar.className = "mini-project-bar";
            bar.contentEditable = "false";
            // Clicks here are not edits of the plan: keep the editor's own
            // block handling (focus, selection, drag) out of them.
            ["mousedown", "click", "keydown", "pointerdown"].forEach((type) => bar.addEventListener(type, (event) => event.stopPropagation()));

            bar.appendChild(this._createMiniDeadline(mini));

            const age = document.createElement("span");
            age.className = "mini-project-chip mini-project-age";
            age.title = `Open since ${mini.created_on}`;
            age.innerHTML = `<i class="fa-regular fa-clock" aria-hidden="true"></i><span>${mini.age_days} d open</span>`;
            bar.appendChild(age);
            bar.appendChild(this._createMiniPlanned(mini));

            const sessions = document.createElement("div");
            sessions.className = "mini-project-sessions";
            if (mini.sessions_needed > 0 && mini.sessions_done >= mini.sessions_needed) sessions.classList.add("is-complete");
            const dots = document.createElement("span");
            dots.className = "mini-project-dots";
            const planned = mini.sessions_planned ?? mini.sessions_done;
            const total = Math.min(Math.max(mini.sessions_needed, planned), 12);
            // Read-only: filled for the sessions marked done, half for the ones
            // booked for it and still to come, empty for those not planned yet.
            dots.setAttribute("aria-hidden", "true");
            sessions.title = `${mini.sessions_done} done / ${planned} planned / ${mini.sessions_needed} needed`;
            if (planned < mini.sessions_needed) sessions.classList.add("is-underplanned");
            for (let i = 0; i < total; i += 1) {
                const dot = document.createElement("span");
                const state = i < mini.sessions_done ? " is-done" : (i < planned ? " is-planned" : "");
                dot.className = `mini-project-dot${state}`;
                dots.appendChild(dot);
            }
            const count = document.createElement("span");
            count.className = "mini-project-count";
            count.innerHTML = `<strong>${mini.sessions_done}</strong> / <span class="mini-project-count-planned">${planned}</span> / ${mini.sessions_needed} sessions`;
            const steppers = document.createElement("span");
            steppers.className = "mini-project-steppers";
            [["−", -1, "One session fewer needed"], ["+", 1, "One session more needed"]].forEach(([label, step, aria]) => {
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = label;
                button.setAttribute("aria-label", aria);
                button.title = aria;
                const next = mini.sessions_needed + step;
                button.disabled = next < 0 || next > 99;
                button.addEventListener("click", () => this._changeMiniProject(mini, { sessions_needed: next }));
                steppers.appendChild(button);
            });
            sessions.append(dots, count, steppers);
            bar.appendChild(sessions);
            return bar;
        }

        /*
         * The planned sessions: the next one ("Thu 11.12 · A") and how many more,
         * or a dashed "Not planned" when there is none - with how many of the
         * project's reserved sessions are there to give it. It opens the
         * session picker for this mini-project.
         */
        _createMiniPlanned(mini) {
            const chip = document.createElement("button");
            chip.type = "button";
            const sessions = mini.sessions || [];
            const next = sessions.find((session) => session.state === "planned");
            if (next) {
                const [year, month, day] = next.date.split("-");
                const more = (mini.planned_count || 1) - 1;
                chip.className = `mini-project-chip mini-project-planned${next.is_today ? " is-today" : ""}`;
                chip.title = `${mini.planned_count} planned - show them`;
                chip.innerHTML = `<i class="fa-regular fa-calendar" aria-hidden="true"></i><span>${next.is_today ? "Today" : `${next.weekday} ${day}.${month}`} · ${next.slot}</span>`
                    + (more > 0 ? `<span class="mini-project-chip-muted">+${more}</span>` : "");
            } else {
                chip.className = "mini-project-chip mini-project-planned is-empty";
                chip.title = "No session planned - plan one";
                chip.innerHTML = "<i class=\"fa-regular fa-calendar\" aria-hidden=\"true\"></i><span>Not planned</span>";
            }
            if (mini.reserved_count) {
                const reserved = document.createElement("span");
                reserved.className = "mini-project-chip-reserved";
                reserved.textContent = `${mini.reserved_count} reserved`;
                chip.title += ` · ${mini.reserved_count} reserved session${mini.reserved_count === 1 ? "" : "s"} of the project to give it`;
                chip.appendChild(reserved);
            }
            chip.addEventListener("click", () => this.options.onMiniProjectSessions?.(mini));
            return chip;
        }

        _createMiniDeadline(mini) {
            const chip = document.createElement("button");
            chip.type = "button";
            if (mini.deadline) {
                const days = mini.deadline_days;
                const tone = days < 0 ? " is-late" : (days <= 3 ? " is-soon" : "");
                const when = days < 0 ? `${-days} d late` : (days === 0 ? "today" : `in ${days} d`);
                chip.className = `mini-project-chip mini-project-deadline${tone}`;
                chip.title = "Change the deadline";
                chip.innerHTML = `<i class="fa-regular fa-calendar-check" aria-hidden="true"></i><span>${mini.deadline_label}</span><span class="mini-project-chip-muted">${when}</span>`;
            } else {
                chip.className = "mini-project-chip mini-project-deadline is-empty";
                chip.title = "Set a deadline";
                chip.innerHTML = "<i class=\"fa-regular fa-calendar-plus\" aria-hidden=\"true\"></i><span>Deadline</span>";
            }
            chip.addEventListener("click", () => {
                // Swap the chip for a date field (and a clear button) in place.
                const editor = document.createElement("span");
                editor.className = "mini-project-chip mini-project-deadline-edit";
                const input = document.createElement("input");
                input.type = "date";
                input.value = mini.deadline || "";
                input.setAttribute("aria-label", "Deadline");
                editor.appendChild(input);
                let settled = false;
                const finish = (value) => {
                    if (settled) return;
                    settled = true;
                    if (value !== undefined && value !== (mini.deadline || "")) {
                        this._changeMiniProject(mini, { deadline: value });
                    } else {
                        editor.replaceWith(chip);
                    }
                };
                if (mini.deadline) {
                    const clear = document.createElement("button");
                    clear.type = "button";
                    clear.className = "mini-project-deadline-clear";
                    clear.setAttribute("aria-label", "Remove the deadline");
                    clear.title = "Remove the deadline";
                    clear.innerHTML = "<i class=\"fa-solid fa-xmark\" aria-hidden=\"true\"></i>";
                    clear.addEventListener("mousedown", (event) => event.preventDefault());
                    clear.addEventListener("click", () => finish(""));
                    editor.appendChild(clear);
                }
                // Typing a date fires "change" as soon as the year has one digit
                // ("0002-12-20"), so only a whole, plausible date is saved here;
                // Enter and leaving the field save what is typed.
                const plausible = (value) => /^(19|20|21)\d{2}-\d{2}-\d{2}$/.test(value || "");
                input.addEventListener("change", () => { if (plausible(input.value)) finish(input.value); });
                input.addEventListener("keydown", (event) => {
                    if (event.key === "Escape") finish(undefined);
                    if (event.key === "Enter") { event.preventDefault(); finish(plausible(input.value) ? input.value : undefined); }
                });
                input.addEventListener("blur", () => setTimeout(() => finish(plausible(input.value) ? input.value : undefined), 150));
                chip.replaceWith(editor);
                input.focus();
                try { input.showPicker?.(); } catch (error) { /* not every browser allows it here */ }
            });
            return chip;
        }

        _blockEls() {
            return Array.from(this.list.querySelectorAll(".pbe-block"));
        }

        _createBlockEl(block, numbers, onlyBlock) {
            const el = document.createElement("div");
            el.className = `pbe-block pbe-type-${block.type}`;
            el.dataset.id = block.id;
            if (isListType(block.type)) {
                el.dataset.level = block.level || 0;
                el.style.setProperty("--pbe-indent", block.level || 0);
            }

            const controls = document.createElement("div");
            controls.className = "pbe-controls";
            const handle = document.createElement("button");
            handle.type = "button";
            handle.className = "pbe-handle";
            handle.title = "Drag to move · click to change type";
            handle.setAttribute("aria-label", "Move block or change its type");
            handle.textContent = "⋮⋮";
            if (this.touchQuery?.matches) {
                handle.addEventListener("touchmove", this._onTouchMove, { passive: false });
            }
            controls.append(handle);
            el.appendChild(controls);

            const marker = document.createElement("div");
            marker.className = "pbe-marker";
            if (block.type === "todo") {
                const label = document.createElement("label");
                label.className = "pbe-check";
                const checkbox = document.createElement("input");
                checkbox.type = "checkbox";
                checkbox.checked = !!block.checked;
                label.appendChild(checkbox);
                marker.appendChild(label);
            } else if (block.type === "bulleted") {
                marker.innerHTML = "<span class=\"pbe-bullet\">•</span>";
            } else if (block.type === "numbered") {
                marker.innerHTML = `<span class="pbe-number">${numbers.get(block.id) || 1}.</span>`;
            }
            el.appendChild(marker);

            if (block.type === "divider") {
                const hr = document.createElement("hr");
                hr.className = "pbe-hr";
                el.appendChild(hr);
            } else {
                const content = document.createElement("div");
                content.className = "pbe-content";
                content.contentEditable = this.supportsPlaintextOnly ? "plaintext-only" : "true";
                content.spellcheck = true;
                content.dataset.placeholder = placeholderFor(block, onlyBlock);
                if (block.type === "todo" && block.checked) {
                    content.classList.add("is-checked");
                }
                renderInlineText(content, block.text || "", isListType(block.type));
                el.appendChild(content);
            }
            return el;
        }

        focusBlock(id, offset = 0) {
            const content = this.list.querySelector(`[data-id="${id}"] .pbe-content`);
            if (content) {
                setCaretOffset(content, offset === "end" ? content.textContent.length : offset);
            }
        }

        // --- editing behaviours ---

        _onInput(event) {
            const ctx = this.blockFromEvent(event);
            if (!ctx || !ctx.content) return;
            ctx.block.text = ctx.content.textContent;

            if (this._updateSlashMenu(ctx)) {
                this.scheduleSave(`text:${ctx.block.id}`);
                return;
            }
            if (this._maybeTransform(ctx)) {
                return; // re-rendered + saved inside
            }
            this._repaintTags(ctx, event);
            // Coalesce a run of typing in the same block into one undo step.
            this.scheduleSave(`text:${ctx.block.id}`);
        }

        /**
         * Repaint the inline Markdown and tags of the block being typed in, caret and all.
         *
         * Only when there is something to paint or something painted already, so
         * an ordinary line is never rebuilt under the caret. Left alone mid-IME
         * composition, where replacing the nodes would drop what is being typed.
         */
        _repaintTags(ctx, event) {
            if (event && event.isComposing) return;
            const { block, content } = ctx;
            const paint = isListType(block.type);
            const painted = content.querySelector(".plan-tag, .pbe-md") !== null;
            if (!painted && !needsPainting(block.text, paint)) return;

            const offset = getCaretOffset(content);
            renderInlineText(content, block.text || "", paint);
            if (offset != null) setCaretOffset(content, offset);
        }

        /**
         * Scroll to the first block carrying ``tag`` and flash it.
         *
         * What the tag list links back to: a tagged line is one line of a long
         * plan, and landing at the top of the page is not landing on it.
         */
        revealTag(tag) {
            const name = String(tag || "").replace(/^#/, "").toLowerCase();
            if (!name) return false;

            const found = this.blocks.find(
                (block) =>
                    isListType(block.type) &&
                    tagsIn(block.text).some((entry) => entry.name.toLowerCase() === name)
            );
            const el = found && this.list.querySelector(`[data-id="${found.id}"]`);
            if (!el) return false;

            // Only scroll when the line is not already there to be read: this runs
            // twice on a page load (before and after the browser's own scroll
            // restoration), and the second run must not yank a reader who has
            // started scrolling on their own.
            const rect = el.getBoundingClientRect();
            if (rect.top < 0 || rect.bottom > window.innerHeight) {
                scrollToElement(el);
            }
            el.classList.add("pbe-tag-found");
            window.setTimeout(() => el.classList.remove("pbe-tag-found"), 2600);
            return true;
        }

        _maybeTransform(ctx) {
            const { block, content } = ctx;
            if (block.type !== "paragraph") return false;
            const offset = getCaretOffset(content);
            if (offset == null) return false;
            const before = block.text.slice(0, offset);

            let match;
            let apply = null;
            if ((match = before.match(/^(#{1,3}) $/))) {
                apply = () => { block.type = `h${match[1].length}`; };
            } else if (/^[-*+] $/.test(before)) {
                apply = () => { block.type = "bulleted"; };
            } else if (/^\d+\. $/.test(before)) {
                apply = () => { block.type = "numbered"; };
            } else if ((match = before.match(/^\[( |x|X)?\] $/))) {
                apply = () => { block.type = "todo"; block.checked = /x/i.test(match[1] || ""); };
            } else if (/^> $/.test(before)) {
                apply = () => { block.type = "quote"; };
            } else if (before === "---" || before === "***") {
                block.type = "divider";
                block.text = "";
                const index = this.indexOf(block.id);
                const next = { id: uid(), type: "paragraph", text: "", level: 0 };
                this.blocks.splice(index + 1, 0, next);
                this.renderAll();
                this.focusBlock(next.id, 0);
                this.scheduleSave();
                return true;
            }

            if (!apply) return false;
            apply();
            block.text = block.text.slice(offset);
            this.renderAll();
            this.focusBlock(block.id, 0);
            this.scheduleSave();
            return true;
        }

        _onKeydown(event) {
            // A Shift+Enter arrives as an insertLineBreak in beforeinput, which an
            // on-screen keyboard's plain Enter can arrive as too; this tells them apart.
            this._shiftEnter = event.key === "Enter" && event.shiftKey;
            if (this.slash && this._slashKeydown(event)) return;

            const ctx = this.blockFromEvent(event);
            if (!ctx) return;
            const { block, content } = ctx;

            if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                this._handleEnter(block, content);
            } else if (event.key === "Backspace") {
                const offset = getCaretOffset(content);
                if (offset === 0 && this._selectionCollapsed()) {
                    event.preventDefault();
                    this._handleBackspaceAtStart(block, content);
                }
            } else if (event.key === "Delete") {
                const offset = getCaretOffset(content);
                if (content && offset === content.textContent.length && this._selectionCollapsed()) {
                    if (this._handleDeleteAtEnd(block)) event.preventDefault();
                }
            } else if (event.key === "Tab") {
                if (isListType(block.type)) {
                    event.preventDefault();
                    block.level = event.shiftKey
                        ? Math.max((block.level || 0) - 1, 0)
                        : Math.min((block.level || 0) + 1, MAX_LEVEL);
                    const offset = getCaretOffset(content);
                    this.renderAll();
                    this.focusBlock(block.id, offset ?? 0);
                    this.scheduleSave();
                } else {
                    event.preventDefault();
                }
            } else if (event.key === "ArrowUp" && content && getCaretOffset(content) === 0) {
                const prev = this.blocks[this.indexOf(block.id) - 1];
                if (prev && prev.type !== "divider") { event.preventDefault(); this.focusBlock(prev.id, "end"); }
            } else if (event.key === "ArrowDown" && content && getCaretOffset(content) === content.textContent.length) {
                const next = this.blocks[this.indexOf(block.id) + 1];
                if (next && next.type !== "divider") { event.preventDefault(); this.focusBlock(next.id, 0); }
            }
        }

        /**
         * Enter and Backspace for keyboards that do not send usable keydowns.
         *
         * On-screen keyboards - Gboard above all - often report keys as
         * "Unidentified" or skip the keydown while a word is being composed, so
         * the keydown handler above never sees them: Enter put a line break into
         * the block instead of starting a new one, and Backspace at the start of a
         * line did nothing. beforeinput says what the key is about to do whatever
         * the keyboard, so the same splitting and merging happens here. A key the
         * keydown handler already took is cancelled there and never reaches this.
         */
        _onBeforeInput(event) {
            const ctx = this.blockFromEvent(event);
            if (!ctx || !ctx.content) return;
            const { block, content } = ctx;
            const type = event.inputType;
            const isEnter =
                type === "insertParagraph" ||
                (type === "insertLineBreak" && !this._shiftEnter) ||
                ((type === "insertText" || type === "insertReplacementText") && event.data === "\n");
            this._shiftEnter = false;

            if (isEnter) {
                event.preventDefault();
                // What a composing keyboard has typed so far is in the line, but
                // maybe not yet in the model.
                block.text = content.textContent;
                if (this.slash) {
                    const commands = this._filteredCommands();
                    if (commands.length) {
                        this._applySlashCommand(commands[this.slash.index] || commands[0]);
                        return;
                    }
                }
                this._handleEnter(block, content);
                return;
            }

            if (!this._selectionCollapsed()) return;
            if (type === "deleteContentBackward" && getCaretOffset(content) === 0) {
                event.preventDefault();
                block.text = content.textContent;
                this._handleBackspaceAtStart(block, content);
            } else if (type === "deleteContentForward" && getCaretOffset(content) === content.textContent.length) {
                block.text = content.textContent;
                if (this._handleDeleteAtEnd(block)) event.preventDefault();
            }
        }

        _selectionCollapsed() {
            const selection = window.getSelection();
            return !selection || selection.isCollapsed;
        }

        _handleEnter(block, content) {
            const offset = content ? (getCaretOffset(content) ?? block.text.length) : 0;
            const before = (block.text || "").slice(0, offset);
            const after = (block.text || "").slice(offset);

            // Enter at the very start of a heading opens a line above it instead of
            // splitting it in two. Splitting would leave the heading behind as an
            // empty one and push its title down as a paragraph - the section would
            // stay put and lose its name. Here the heading keeps its text, so the
            // whole section moves down with it, and a plain text block takes the
            // place the heading came from.
            if (isHeadingType(block.type) && offset === 0 && (block.text || "").trim()) {
                const above = { id: uid(), type: "paragraph", text: "", level: 0 };
                this.blocks.splice(this.indexOf(block.id), 0, above);
                this.renderAll();
                this.focusBlock(above.id, 0);
                this.scheduleSave();
                return;
            }

            // Pressing Enter on an empty list/quote item exits back to a paragraph.
            if ((isListType(block.type) || block.type === "quote") && !block.text.trim()) {
                block.type = "paragraph";
                block.level = 0;
                this.renderAll();
                this.focusBlock(block.id, 0);
                this.scheduleSave();
                return;
            }

            block.text = before;
            let nextType = "paragraph";
            let nextLevel = 0;
            if (isListType(block.type) || block.type === "quote") {
                nextType = block.type;
                nextLevel = block.level || 0;
            }
            const next = { id: uid(), type: nextType, text: after, level: nextLevel, checked: false };
            this.blocks.splice(this.indexOf(block.id) + 1, 0, next);
            this.renderAll();
            this.focusBlock(next.id, 0);
            this.scheduleSave();
        }

        _handleBackspaceAtStart(block, content) {
            if (block.type !== "paragraph") {
                if (isListType(block.type) && (block.level || 0) > 0) {
                    block.level -= 1;
                } else {
                    block.type = "paragraph";
                    block.level = 0;
                }
                this.renderAll();
                this.focusBlock(block.id, 0);
                this.scheduleSave();
                return;
            }

            const index = this.indexOf(block.id);
            if (index <= 0) return;
            const prev = this.blocks[index - 1];
            if (prev.type === "divider") {
                this.blocks.splice(index - 1, 1);
                this.renderAll();
                this.focusBlock(block.id, 0);
                this.scheduleSave();
                return;
            }
            const caret = prev.text.length;
            prev.text += block.text;
            this.blocks.splice(index, 1);
            this.renderAll();
            this.focusBlock(prev.id, caret);
            this.scheduleSave();
        }

        _handleDeleteAtEnd(block) {
            const index = this.indexOf(block.id);
            const next = this.blocks[index + 1];
            if (!next) return false;
            if (next.type === "divider") {
                this.blocks.splice(index + 1, 1);
                this.renderAll();
                this.focusBlock(block.id, block.text.length);
                this.scheduleSave();
                return true;
            }
            if (next.type !== "paragraph" && block.text.length) return false;
            const caret = block.text.length;
            block.text += next.text;
            this.blocks.splice(index + 1, 1);
            this.renderAll();
            this.focusBlock(block.id, caret);
            this.scheduleSave();
            return true;
        }

        // --- slash menu ---

        _updateSlashMenu(ctx) {
            const { block, content, el } = ctx;
            const offset = getCaretOffset(content);
            if (offset == null) { this._closeSlash(); return false; }
            const before = block.text.slice(0, offset);
            const match = before.match(/(?:^|\s)\/([\w-]*)$/);
            if (!match) { this._closeSlash(); return false; }

            const query = match[1].toLowerCase();
            const slashStart = offset - match[1].length - 1;
            this.slash = { blockId: block.id, start: slashStart, query, index: 0 };
            this._renderSlashMenu(el);
            return true;
        }

        _filteredCommands() {
            const query = this.slash ? this.slash.query : "";
            if (!query) return SLASH_COMMANDS;
            return SLASH_COMMANDS.filter((cmd) => cmd.label.toLowerCase().includes(query) || cmd.key.includes(query));
        }

        _renderSlashMenu(blockEl) {
            const commands = this._filteredCommands();
            if (!commands.length) { this._closeSlash(); return; }
            if (this.slash.index >= commands.length) this.slash.index = 0;

            this.menu.innerHTML = commands.map((cmd, i) => `
                <button type="button" class="pbe-slash-item ${i === this.slash.index ? "is-active" : ""}" data-key="${cmd.key}">
                    <span class="pbe-slash-label">${cmd.label}</span>
                    <span class="pbe-slash-hint">${cmd.hint}</span>
                </button>
            `).join("");
            this.menu.classList.remove("d-none");

            this._placeMenu(this.menu, blockEl.getBoundingClientRect());
        }

        /**
         * Put a menu under its anchor - or above it, when the space below is
         * hidden by the on-screen keyboard and the toolbar on top of it.
         *
         * The menus live inside the editor (absolutely placed), so the viewport
         * rectangles are turned into offsets from it. Whatever room there is
         * becomes the menu's height, and the rest scrolls.
         */
        _placeMenu(menu, anchorRect) {
            const rootRect = this.root.getBoundingClientRect();
            const viewport = window.visualViewport;
            const visibleTop = viewport ? viewport.offsetTop : 0;
            let visibleBottom = viewport ? viewport.offsetTop + viewport.height : window.innerHeight;
            if (this.touchbar && !this.touchbar.hidden) {
                visibleBottom = Math.min(visibleBottom, this.touchbar.getBoundingClientRect().top);
            }

            menu.style.maxHeight = "";
            const natural = menu.offsetHeight;
            const below = visibleBottom - anchorRect.bottom - 8;
            const above = anchorRect.top - visibleTop - 8;
            const placeAbove = natural > below && above > below;
            const room = Math.max(placeAbove ? above : below, 120);
            if (natural > room) menu.style.maxHeight = `${room}px`;
            const height = Math.min(natural, room);

            const top = placeAbove ? anchorRect.top - height - 4 : anchorRect.bottom + 4;
            const maxLeft = Math.max((viewport ? viewport.width : window.innerWidth) - menu.offsetWidth - 8, 0);
            const left = Math.min(Math.max(anchorRect.left, 8), maxLeft);
            menu.style.top = `${top - rootRect.top}px`;
            menu.style.left = `${left - rootRect.left}px`;
        }

        _slashKeydown(event) {
            const commands = this._filteredCommands();
            if (!commands.length) return false;
            if (event.key === "ArrowDown") {
                event.preventDefault();
                this.slash.index = (this.slash.index + 1) % commands.length;
                this._renderSlashMenu(this.list.querySelector(`[data-id="${this.slash.blockId}"]`));
                return true;
            }
            if (event.key === "ArrowUp") {
                event.preventDefault();
                this.slash.index = (this.slash.index - 1 + commands.length) % commands.length;
                this._renderSlashMenu(this.list.querySelector(`[data-id="${this.slash.blockId}"]`));
                return true;
            }
            if (event.key === "Enter" || event.key === "Tab") {
                event.preventDefault();
                this._applySlashCommand(commands[this.slash.index]);
                return true;
            }
            if (event.key === "Escape") {
                event.preventDefault();
                this._closeSlash();
                return true;
            }
            return false;
        }

        _applySlashCommand(command) {
            const slash = this.slash;
            const block = this.byId(slash.blockId);
            this._closeSlash();
            if (!block) return;

            const content = this.list.querySelector(`[data-id="${block.id}"] .pbe-content`);
            const offset = content ? (getCaretOffset(content) ?? block.text.length) : block.text.length;
            const remaining = block.text.slice(0, slash.start) + block.text.slice(offset);

            if (command.divider) {
                if (remaining.trim()) {
                    block.text = remaining;
                    const divider = { id: uid(), type: "divider", text: "", level: 0 };
                    const para = { id: uid(), type: "paragraph", text: "", level: 0 };
                    this.blocks.splice(this.indexOf(block.id) + 1, 0, divider, para);
                    this.renderAll();
                    this.focusBlock(para.id, 0);
                } else {
                    block.type = "divider";
                    block.text = "";
                    if (this.indexOf(block.id) === this.blocks.length - 1) {
                        const para = { id: uid(), type: "paragraph", text: "", level: 0 };
                        this.blocks.push(para);
                        this.renderAll();
                        this.focusBlock(para.id, 0);
                    } else {
                        this.renderAll();
                    }
                }
                this.scheduleSave();
                return;
            }

            block.text = remaining;
            command.apply(block);
            this.renderAll();
            this.focusBlock(block.id, Math.min(slash.start, block.text.length));
            this.scheduleSave();
        }

        _closeSlash() {
            this.slash = null;
            this.menu.classList.add("d-none");
            this.menu.innerHTML = "";
        }

        // --- clicks / checkboxes / focus ---

        _onClick(event) {
            const archiveBtn = event.target.closest(".project-section-archive-button");
            if (archiveBtn) {
                event.preventDefault();
                this.options.onArchiveSection?.(Number(archiveBtn.dataset.archiveSection));
                return;
            }
            this._focusFromTap(event);
        }

        /**
         * Start editing a line wherever the line is tapped, not only on its letters.
         *
         * An iPad only puts the caret into a line when the tap lands on its text:
         * a tap past the end of the line did nothing. On a touch tap inside a
         * line's own box - its full width, and the gap above it that belongs to
         * it - the editor checks whether the line got the caret, and if not puts
         * it there itself: at the letter under the finger, or at the end of the
         * line. It happens inside the tap, which is what lets iOS bring the
         * keyboard up for it.
         *
         * A tap anywhere else - the card around the lines, its margins, the bullet
         * or the handle - is left alone and raises no keyboard: reading the plan
         * and touching the page must not start editing it.
         */
        _focusFromTap(event) {
            if (this._lastPointerType === "mouse" || this.drag || this.selectedIds.length) return;
            const target = event.target;
            if (target.closest("a, button, input, label, .pbe-handle, .pbe-check, .pbe-marker")) return;

            const el = target.closest(".pbe-block");
            if (!el || !this.list.contains(el)) return;
            const content = el.querySelector(".pbe-content");
            if (!content) return;

            // Only the line's own box: as wide as the text can run, from the gap
            // above it down to its last line.
            const box = content.getBoundingClientRect();
            const rowTop = el.getBoundingClientRect().top;
            const inside = event.clientX >= box.left - 4 && event.clientX <= box.right + 4
                && event.clientY >= rowTop && event.clientY <= box.bottom + 4;
            if (!inside) return;

            const selection = window.getSelection();
            const caretHere = document.activeElement === content
                && selection && selection.rangeCount && content.contains(selection.anchorNode);
            // The browser placed the caret itself: leave its choice alone.
            if (caretHere && target.closest(".pbe-content") === content) return;

            const offset = this._offsetFromPoint(content, event.clientX, event.clientY);
            setCaretOffset(content, offset ?? content.textContent.length);
        }

        // The character offset under a point, or null when the point is not over
        // the line's text.
        _offsetFromPoint(content, x, y) {
            let node = null;
            let offset = 0;
            if (document.caretRangeFromPoint) {
                const range = document.caretRangeFromPoint(x, y);
                if (range) { node = range.startContainer; offset = range.startOffset; }
            } else if (document.caretPositionFromPoint) {
                const position = document.caretPositionFromPoint(x, y);
                if (position) { node = position.offsetNode; offset = position.offset; }
            }
            if (!node || !content.contains(node)) return null;
            const range = document.createRange();
            range.selectNodeContents(content);
            range.setEnd(node, offset);
            return range.toString().length;
        }

        // --- block menu (change type / add / duplicate / delete) ---

        _openBlockMenu(blockId, anchorEl) {
            if (this.blockMenuFor === blockId && !this.blockMenu.classList.contains("d-none")) {
                this._closeBlockMenu();
                return;
            }
            const block = this.byId(blockId);
            if (!block) return;
            this.blockMenuFor = blockId;

            // When the clicked block is part of a multi-block selection, "Turn into"
            // retypes the whole selection at once. Only badge a type as current when
            // every targeted block already shares it.
            const targetIds = this._menuTargetIds(blockId);
            const multiple = targetIds.length > 1;
            const typeKeyOf = (b) => (b && b.type === "paragraph" ? "text" : b && b.type);
            const targetTypes = new Set(targetIds.map((id) => typeKeyOf(this.byId(id))));
            const currentKey = targetTypes.size === 1 ? [...targetTypes][0] : null;

            const turnItems = SLASH_COMMANDS.map((cmd) => `
                <button type="button" class="pbe-menu-item ${cmd.key === currentKey ? "is-current" : ""}" data-action="turn" data-key="${cmd.key}">
                    <span class="pbe-menu-label">${cmd.label}</span>
                    ${cmd.key === currentKey ? "<span class=\"pbe-menu-check\">✓</span>" : ""}
                </button>`).join("");

            // "Move to first section" is only offered when it would actually move
            // something: there has to be a section to move into, and the blocks must
            // not already be sitting in it. The count is of the blocks that would
            // move, not of the whole selection - a heading in it stays where it is.
            const movable = this._movableToFirstSection(targetIds);
            const moveItem = movable.length
                ? `<div class="pbe-menu-sep"></div>
                <button type="button" class="pbe-menu-item" data-action="first-section"><span class="pbe-menu-label">${movable.length > 1 ? `Move ${movable.length} blocks to first section` : "Move to first section"}</span></button>`
                : "";

            this.blockMenu.innerHTML = `
                <div class="pbe-menu-heading">${multiple ? `Turn ${targetIds.length} blocks into` : "Turn into"}</div>
                ${turnItems}
                ${moveItem}
                <div class="pbe-menu-sep"></div>
                <button type="button" class="pbe-menu-item" data-action="add-below"><span class="pbe-menu-label">Add block below</span></button>
                <button type="button" class="pbe-menu-item" data-action="duplicate"><span class="pbe-menu-label">Duplicate</span></button>
                <button type="button" class="pbe-menu-item pbe-menu-danger" data-action="delete"><span class="pbe-menu-label">Delete</span></button>
            `;
            this.blockMenu.classList.remove("d-none");
            (anchorEl.closest(".pbe-block") || this.list.querySelector(`[data-id="${blockId}"]`))?.classList.add("pbe-menu-open");

            this._placeMenu(this.blockMenu, anchorEl.getBoundingClientRect());
        }

        _closeBlockMenu() {
            this.blockMenuFor = null;
            this.blockMenu.classList.add("d-none");
            this.blockMenu.innerHTML = "";
            this.list.querySelectorAll(".pbe-menu-open").forEach((el) => el.classList.remove("pbe-menu-open"));
        }

        _onBlockMenuClick(event) {
            const item = event.target.closest("[data-action]");
            if (!item) return;
            const action = item.dataset.action;
            const blockId = this.blockMenuFor;
            this._closeBlockMenu();
            if (!blockId || this.indexOf(blockId) < 0) return;

            if (action === "turn") {
                this._turnInto(blockId, item.dataset.key);
            } else if (action === "first-section") {
                this._moveToFirstSection(blockId);
            } else if (action === "add-below") {
                const next = { id: uid(), type: "paragraph", text: "", level: 0 };
                this.blocks.splice(this.indexOf(blockId) + 1, 0, next);
                this.renderAll();
                this.focusBlock(next.id, 0);
                this.scheduleSave();
            } else if (action === "duplicate") {
                const index = this.indexOf(blockId);
                const copy = { ...this.blocks[index], id: uid() };
                this.blocks.splice(index + 1, 0, copy);
                this.renderAll();
                this.focusBlock(copy.id, "end");
                this.scheduleSave();
            } else if (action === "delete") {
                const index = this.indexOf(blockId);
                this.blocks.splice(index, 1);
                if (!this.blocks.length) {
                    this.blocks.push({ id: uid(), type: "paragraph", text: "", level: 0 });
                }
                this.renderAll();
                const focus = this.blocks[Math.min(Math.max(index - 1, 0), this.blocks.length - 1)];
                this.focusBlock(focus.id, "end");
                this.scheduleSave();
            }
        }

        // Where the first section ends: the index of the second top-level heading,
        // or the end of the plan when there is only one section. -1 when the plan
        // has no sections at all.
        _firstSectionBounds() {
            const start = this.blocks.findIndex((block) => block.type === "h1");
            if (start < 0) return null;
            const next = this.blocks.findIndex((block, index) => index > start && block.type === "h1");
            return { start, end: next < 0 ? this.blocks.length : next };
        }

        // The blocks a "move to first section" would actually move: everything
        // targeted except the ones already inside the first section and the top-level
        // headings, which are the section boundaries themselves - moving one would
        // carve up the sections rather than move a block between them.
        _movableToFirstSection(targetIds) {
            const bounds = this._firstSectionBounds();
            if (!bounds) return [];
            return targetIds.filter((id) => {
                const index = this.indexOf(id);
                if (index < 0 || this.blocks[index].type === "h1") return false;
                return !(index > bounds.start && index < bounds.end);
            });
        }

        /**
         * Send a block - or a whole selection - to the end of the plan's first section.
         *
         * The first section is the step being worked on, so this is the "do this
         * next" button: a task written anywhere in the plan lands under the first
         * heading without a drag across the page. Appending rather than inserting
         * at the top keeps the section's own order intact, the way the plan-section
         * archive appends too.
         */
        _moveToFirstSection(blockId) {
            const ids = this._movableToFirstSection(this._menuTargetIds(blockId));
            if (!ids.length) return;
            const bounds = this._firstSectionBounds();

            const idSet = new Set(ids);
            const moved = this.blocks.filter((block) => idSet.has(block.id));
            // Blocks pulled out from above the drop point shift it up by as many.
            const removedBefore = this.blocks.slice(0, bounds.end).filter((block) => idSet.has(block.id)).length;
            const remaining = this.blocks.filter((block) => !idSet.has(block.id));
            const insertAt = Math.max(0, Math.min(bounds.end - removedBefore, remaining.length));
            remaining.splice(insertAt, 0, ...moved);
            this.blocks = remaining;

            this.renderAll();
            if (this.selectedIds.length <= 1) {
                this.focusBlock(moved[0].id, "end");
            }
            this.scheduleSave();
        }

        // The blocks a block-menu action targets: the whole block selection when the
        // clicked block belongs to it, otherwise just that one block.
        _menuTargetIds(blockId) {
            if (this.selectedIds.length > 1 && this.selectedIds.includes(blockId)) {
                const selected = new Set(this.selectedIds);
                return this.blocks.filter((block) => selected.has(block.id)).map((block) => block.id);
            }
            return [blockId];
        }

        _turnInto(blockId, key) {
            const command = SLASH_COMMANDS.find((cmd) => cmd.key === key);
            if (!command) return;
            const ids = this._menuTargetIds(blockId);
            ids.forEach((id) => {
                const block = this.byId(id);
                if (!block) return;
                if (command.divider) {
                    block.type = "divider";
                    block.text = "";
                } else {
                    command.apply(block);
                }
                if (!isListType(block.type)) block.level = 0;
            });
            this.renderAll();
            // Keep a multi-block selection highlighted (renderAll repaints it);
            // for a single block, drop the caret back into it.
            if (this.selectedIds.length <= 1) {
                this.focusBlock(blockId, "end");
            }
            this.scheduleSave();
        }

        _onChange(event) {
            const checkbox = event.target.closest(".pbe-check input[type=checkbox]");
            if (!checkbox) return;
            const ctx = this.blockFromEvent(event);
            if (!ctx || ctx.block.type !== "todo") return;
            ctx.block.checked = checkbox.checked;
            ctx.content?.classList.toggle("is-checked", checkbox.checked);
            this.scheduleSave();
        }

        _onFocusIn(event) {
            const el = event.target.closest(".pbe-block");
            if (el) el.classList.add("is-focused");
            if (el && event.target.closest(".pbe-content") && this.touchQuery?.matches) {
                this._showTouchbar(el.dataset.id);
            }
        }

        _onFocusOut(event) {
            const el = event.target.closest(".pbe-block");
            if (el) el.classList.remove("is-focused");
            // A re-render drops the focused line and focuses its replacement in the
            // same turn, so whether the editing really ended is asked afterwards.
            window.setTimeout(() => {
                const active = document.activeElement;
                if (!active || !active.closest || !active.closest(".pbe-content") || !this.root.contains(active)) {
                    this._hideTouchbar();
                }
            }, 0);
            // Close the slash menu unless focus moved into the menu itself.
            if (this.slash && !this.root.contains(event.relatedTarget)) {
                this._closeSlash();
            }
        }

        _onPaste(event) {
            const text = event.clipboardData?.getData("text/plain");
            if (!text || !text.includes("\n")) return; // let single-line paste happen natively
            event.preventDefault();
            const ctx = this.blockFromEvent(event);
            if (!ctx) return;
            const { block, content } = ctx;
            const offset = getCaretOffset(content) ?? block.text.length;
            const before = block.text.slice(0, offset);
            const after = block.text.slice(offset);

            const pasted = parseMarkdown(text);
            const wasEmpty = !before && !after;
            block.text = before + (pasted[0].text || "");
            // Only adopt the pasted block's type when dropping onto an empty line;
            // pasting into existing text keeps that line's type and just merges text.
            if (wasEmpty && pasted[0].type !== "paragraph") {
                block.type = pasted[0].type;
                block.level = pasted[0].level || 0;
                block.checked = pasted[0].checked;
            }
            const rest = pasted.slice(1);
            if (after) rest.push({ id: uid(), type: "paragraph", text: after, level: 0 });
            const index = this.indexOf(block.id);
            this.blocks.splice(index + 1, 0, ...rest);
            this.renderAll();
            const last = rest.length ? rest[rest.length - 1].id : block.id;
            this.focusBlock(last, "end");
            this.scheduleSave();
        }

        // --- toolbar above the on-screen keyboard (touch screens) ---

        /**
         * What a phone keyboard has no keys for, in a strip on top of it.
         *
         * There is no Tab to indent with, no mouse to drag a block with, and the
         * handle's menu is a long reach on a small screen, so while a line is
         * being edited on a touch screen this offers the same things as buttons:
         * a to-do, a bullet or a section heading (a second tap turns the line back
         * into text), indenting, moving the line up or down, the block menu, and
         * putting the keyboard away. The buttons never take the focus, so the
         * keyboard stays up between taps.
         */
        _buildTouchbar() {
            const bar = document.createElement("div");
            bar.className = "pbe-touchbar";
            bar.hidden = true;
            bar.setAttribute("role", "toolbar");
            bar.setAttribute("aria-label", "Line tools");
            const buttons = [
                { action: "todo", icon: "fa-regular fa-square-check", label: "To-do" },
                { action: "bulleted", icon: "fa-solid fa-list-ul", label: "Bulleted list" },
                { action: "h1", icon: "fa-solid fa-heading", label: "Section heading" },
                { action: "outdent", icon: "fa-solid fa-outdent", label: "Outdent" },
                { action: "indent", icon: "fa-solid fa-indent", label: "Indent" },
                { action: "up", icon: "fa-solid fa-arrow-up", label: "Move line up" },
                { action: "down", icon: "fa-solid fa-arrow-down", label: "Move line down" },
                { action: "menu", icon: "fa-solid fa-ellipsis", label: "More" },
            ];
            bar.innerHTML = buttons.map((button) => `
                <button type="button" class="pbe-touchbar-button" data-touch-action="${button.action}" title="${button.label}" aria-label="${button.label}">
                    <i class="${button.icon}" aria-hidden="true"></i>
                </button>`).join("") + `
                <button type="button" class="pbe-touchbar-button pbe-touchbar-done" data-touch-action="done" title="Done — put the keyboard away" aria-label="Done">
                    <i class="fa-solid fa-check" aria-hidden="true"></i>
                </button>`;

            // Keep the caret - and the keyboard - where they are.
            bar.addEventListener("pointerdown", (event) => event.preventDefault());
            bar.addEventListener("mousedown", (event) => event.preventDefault());
            bar.addEventListener("click", (event) => {
                event.stopPropagation();
                const button = event.target.closest("[data-touch-action]");
                if (button && !button.disabled) this._onTouchbarAction(button.dataset.touchAction);
            });
            document.body.appendChild(bar);
            return bar;
        }

        _showTouchbar(blockId) {
            if (!this.touchbar) this.touchbar = this._buildTouchbar();
            this._touchBlockId = blockId;
            this.touchbar.hidden = false;
            document.body.classList.add("pbe-touchbar-open");
            this._syncTouchbar();
            this._positionTouchbar();
        }

        _hideTouchbar() {
            if (!this.touchbar || this.touchbar.hidden) return;
            this.touchbar.hidden = true;
            document.body.classList.remove("pbe-touchbar-open");
            if (this.blockMenuFor) this._closeBlockMenu();
        }

        // Which buttons apply to the line being edited, and which type it already is.
        _syncTouchbar() {
            const block = this.byId(this._touchBlockId);
            if (!this.touchbar || !block) return;
            const index = this.indexOf(block.id);
            const states = {
                outdent: isListType(block.type) && (block.level || 0) > 0,
                indent: isListType(block.type) && (block.level || 0) < MAX_LEVEL,
                up: index > 0,
                down: index < this.blocks.length - 1,
            };
            this.touchbar.querySelectorAll("[data-touch-action]").forEach((button) => {
                const action = button.dataset.touchAction;
                if (action in states) button.disabled = !states[action];
                const isType = action === "todo" || action === "bulleted" || action === "h1";
                button.classList.toggle("is-active", isType && block.type === action);
                if (isType) button.setAttribute("aria-pressed", block.type === action ? "true" : "false");
            });
        }

        /**
         * Sit on top of the keyboard. A fixed element is laid out against the
         * layout viewport, which the keyboard does not shrink on iOS, so the bar
         * is moved to the bottom of the visual viewport - what is actually left
         * on screen - and the line being edited is scrolled out from under it.
         */
        _positionTouchbar(revealLine = true) {
            const bar = this.touchbar;
            if (!bar || bar.hidden) return;
            const viewport = window.visualViewport;
            const bottom = viewport ? viewport.offsetTop + viewport.height : window.innerHeight;
            bar.style.left = `${viewport ? viewport.offsetLeft : 0}px`;
            bar.style.width = `${viewport ? viewport.width : window.innerWidth}px`;
            const top = bottom - bar.offsetHeight;
            bar.style.top = `${top}px`;

            // Only when the keyboard opens or resizes, or a line is moved: while
            // the reader scrolls, pulling the line back into view would fight them.
            const content = revealLine ? document.activeElement?.closest?.(".pbe-content") : null;
            if (content && this.root.contains(content)) {
                const rect = content.getBoundingClientRect();
                if (rect.bottom > top - 8) window.scrollBy(0, rect.bottom - top + 16);
            }
        }

        _onTouchbarAction(action) {
            const block = this.byId(this._touchBlockId);
            if (action === "done") {
                document.activeElement?.blur?.();
                this._hideTouchbar();
                return;
            }
            if (!block) return;
            if (action === "menu") {
                // Anchored on the whole bar, so the menu opens clear above it.
                this._openBlockMenu(block.id, this.touchbar);
                return;
            }
            if (this.blockMenuFor) this._closeBlockMenu();

            const content = this.list.querySelector(`[data-id="${block.id}"] .pbe-content`);
            const offset = content ? (getCaretOffset(content) ?? (block.text || "").length) : 0;
            if (content) block.text = content.textContent;

            if (action === "todo" || action === "bulleted" || action === "h1") {
                // A second tap on the type the line already has turns it back into text.
                const command = SLASH_COMMANDS.find((cmd) => cmd.key === (block.type === action ? "text" : action));
                command.apply(block);
                if (!isListType(block.type)) block.level = 0;
            } else if (action === "indent" || action === "outdent") {
                if (!isListType(block.type)) return;
                block.level = action === "indent"
                    ? Math.min((block.level || 0) + 1, MAX_LEVEL)
                    : Math.max((block.level || 0) - 1, 0);
            } else if (action === "up" || action === "down") {
                const index = this.indexOf(block.id);
                const target = action === "up" ? index - 1 : index + 1;
                if (target < 0 || target >= this.blocks.length) return;
                [this.blocks[index], this.blocks[target]] = [this.blocks[target], this.blocks[index]];
            } else {
                return;
            }
            this.renderAll();
            this.focusBlock(block.id, offset);
            this._syncTouchbar();
            if (action === "up" || action === "down") {
                this.list.querySelector(`[data-id="${block.id}"]`)?.scrollIntoView({ block: "nearest" });
                this._positionTouchbar();
            }
            this.scheduleSave();
        }

        // --- drag to reorder (pointer based, works with mouse and touch) ---

        _onPointerDown(event) {
            this._lastPointerType = event.pointerType || "mouse";
            const handle = event.target.closest(".pbe-handle");
            if (!handle) {
                // Selecting several blocks by dragging across them is a mouse
                // gesture: with a finger the same movement is a scroll.
                if (this._lastPointerType === "mouse") {
                    this._maybeStartBlockSelection(event);
                } else if (this.selectedIds.length) {
                    this._clearBlockSelection();
                }
                return;
            }
            const el = handle.closest(".pbe-block");
            if (!el) return;
            event.preventDefault();

            const blockId = el.dataset.id;
            // Grabbing the handle of a selected block drags the whole selection.
            const dragMultiple = this.selectedIds.includes(blockId) && this.selectedIds.length > 1;
            const dragIds = dragMultiple ? [...this.selectedIds] : [blockId];
            if (!dragMultiple) this._clearBlockSelection();
            const idSet = new Set(dragIds);

            // A mouse drags as soon as it moves. A finger has to hold the handle
            // first, so that a swipe starting on it still scrolls the page: moving
            // before the hold is up lets the page take the gesture.
            const isTouch = this._lastPointerType !== "mouse";
            const startX = event.clientX;
            const startY = event.clientY;
            let started = false;
            let armed = !isTouch;
            let holdTimer = null;
            handle.setPointerCapture?.(event.pointerId);

            const cleanup = () => {
                window.clearTimeout(holdTimer);
                this._touchDragArmed = false;
                el.classList.remove("pbe-drag-armed");
                document.removeEventListener("pointermove", move);
                document.removeEventListener("pointerup", up);
                document.removeEventListener("pointercancel", cancel);
            };
            if (isTouch) {
                holdTimer = window.setTimeout(() => {
                    armed = true;
                    this._touchDragArmed = true;
                    el.classList.add("pbe-drag-armed");
                    navigator.vibrate?.(10);
                }, 300);
            }

            const move = (moveEvent) => {
                const distance = Math.abs(moveEvent.clientX - startX) + Math.abs(moveEvent.clientY - startY);
                if (!started) {
                    if (!armed) {
                        // Moved before the hold was up: a scroll, not a drag.
                        if (distance > 8) cleanup();
                        return;
                    }
                    if (!isTouch && distance < 5) {
                        return; // below the drag threshold: still a potential click
                    }
                    started = true;
                    this.drag = { idSet, targetIndex: null };
                    this._blockEls().forEach((b) => { if (idSet.has(b.dataset.id)) b.classList.add("pbe-dragging"); });
                    this._closeBlockMenu();
                }
                this._dragMove(moveEvent);
            };
            const up = (upEvent) => {
                cleanup();
                if (started) {
                    this._dragEnd(upEvent);
                } else {
                    // A click on the handle (no drag): open the block menu.
                    this._openBlockMenu(blockId, handle);
                }
            };
            // The browser took the gesture (a scroll, a system swipe): nothing moves.
            const cancel = () => {
                cleanup();
                if (started) {
                    this._blockEls().forEach((row) => row.classList.remove("pbe-drop-before", "pbe-drop-after", "pbe-dragging"));
                    this.drag = null;
                }
            };
            document.addEventListener("pointermove", move);
            document.addEventListener("pointerup", up);
            document.addEventListener("pointercancel", cancel);
        }

        _dragMove(event) {
            if (!this.drag) return;
            const idSet = this.drag.idSet;
            const rows = this._blockEls();
            rows.forEach((row) => row.classList.remove("pbe-drop-before", "pbe-drop-after"));

            let targetRow = null;
            let placeAfter = false;
            for (const row of rows) {
                if (idSet.has(row.dataset.id)) continue; // don't target a block being dragged
                const rect = row.getBoundingClientRect();
                if (event.clientY >= rect.top) {
                    targetRow = row;
                    placeAfter = event.clientY > rect.top + rect.height / 2;
                }
            }

            if (!targetRow) {
                const first = rows.find((row) => !idSet.has(row.dataset.id));
                if (first) { first.classList.add("pbe-drop-before"); this.drag.targetIndex = this.indexOf(first.dataset.id); }
                return;
            }
            targetRow.classList.add(placeAfter ? "pbe-drop-after" : "pbe-drop-before");
            const targetIdx = this.indexOf(targetRow.dataset.id);
            this.drag.targetIndex = placeAfter ? targetIdx + 1 : targetIdx;
        }

        _dragEnd() {
            if (!this.drag) return;
            const { idSet, targetIndex } = this.drag;
            this._blockEls().forEach((row) => row.classList.remove("pbe-drop-before", "pbe-drop-after", "pbe-dragging"));
            this.drag = null;
            if (targetIndex == null) return;

            // Pull out the dragged block(s) in document order and re-insert them as a
            // contiguous run at the drop point (works for one block or a whole selection).
            const moved = this.blocks.filter((block) => idSet.has(block.id));
            if (!moved.length) return;
            const removedBefore = this.blocks.slice(0, targetIndex).filter((block) => idSet.has(block.id)).length;
            const remaining = this.blocks.filter((block) => !idSet.has(block.id));
            const insertAt = Math.max(0, Math.min(targetIndex - removedBefore, remaining.length));
            remaining.splice(insertAt, 0, ...moved);
            this.blocks = remaining;
            this.renderAll(); // repaints the (still-selected) moved blocks
            // Keep focus in the editor after a single-block move so Ctrl+Z reaches it.
            if (!this.selectedIds.length) this.focusBlock(moved[0].id, "end");
            this.scheduleSave();
        }

        // --- multi-block selection (drag across blocks to select a range) ---

        _maybeStartBlockSelection(event) {
            if (event.button !== 0) return;
            const content = event.target.closest(".pbe-content");
            if (!content) { this._clearBlockSelection(); return; }
            const startEl = content.closest(".pbe-block");
            if (!startEl) return;
            const startId = startEl.dataset.id;
            // A fresh press clears any existing block selection; single-block text
            // selection stays native until the drag crosses into another block.
            this._clearBlockSelection();

            let selecting = false;
            const onMove = (moveEvent) => {
                const overEl = document.elementFromPoint(moveEvent.clientX, moveEvent.clientY);
                const overBlock = overEl && overEl.closest ? overEl.closest(".pbe-block") : null;
                if (!overBlock || !this.list.contains(overBlock)) return;
                if (overBlock.dataset.id === startId && !selecting) return; // still within one block

                if (!selecting) {
                    selecting = true;
                    this.list.classList.add("pbe-selecting");
                }
                window.getSelection()?.removeAllRanges();
                this._selectBlockRange(startId, overBlock.dataset.id);
                moveEvent.preventDefault();
            };
            const onUp = () => {
                document.removeEventListener("pointermove", onMove);
                document.removeEventListener("pointerup", onUp);
                document.removeEventListener("pointercancel", onUp);
                this.list.classList.remove("pbe-selecting");
                if (selecting) {
                    // Drop the caret so the block selection is the only visible one.
                    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
                }
            };
            document.addEventListener("pointermove", onMove);
            document.addEventListener("pointerup", onUp);
            document.addEventListener("pointercancel", onUp);
        }

        _selectBlockRange(idA, idB) {
            const a = this.indexOf(idA);
            const b = this.indexOf(idB);
            if (a < 0 || b < 0) return;
            const lo = Math.min(a, b);
            const hi = Math.max(a, b);
            this.selectedIds = this.blocks.slice(lo, hi + 1).map((block) => block.id);
            this._paintSelection();
        }

        _paintSelection() {
            const selected = new Set(this.selectedIds);
            this._blockEls().forEach((el) => el.classList.toggle("pbe-selected", selected.has(el.dataset.id)));
        }

        _clearBlockSelection() {
            if (!this.selectedIds.length) return;
            this.selectedIds = [];
            this.list.querySelectorAll(".pbe-selected").forEach((el) => el.classList.remove("pbe-selected"));
        }

        _selectedMarkdown() {
            const selected = new Set(this.selectedIds);
            return serializeBlocks(this.blocks.filter((block) => selected.has(block.id)));
        }

        _deleteSelected() {
            if (!this.selectedIds.length) return;
            const selected = new Set(this.selectedIds);
            const firstIndex = this.blocks.findIndex((block) => selected.has(block.id));
            this.blocks = this.blocks.filter((block) => !selected.has(block.id));
            if (!this.blocks.length) {
                this.blocks.push({ id: uid(), type: "paragraph", text: "", level: 0 });
            }
            this.selectedIds = [];
            this.renderAll();
            const focus = this.blocks[Math.min(firstIndex, this.blocks.length - 1)] || this.blocks[0];
            this.focusBlock(focus.id, 0);
            this.scheduleSave();
        }

        // --- autosave ---

        getMarkdown() { return serializeBlocks(this.blocks); }

        setMarkdown(markdown) {
            this.blocks = parseMarkdown(markdown);
            this.selectedIds = [];
            this.renderAll();
            // A wholesale replacement (mode switch, archive/restore) starts a fresh history.
            this.undoStack = [this._snapshot()];
            this.redoStack = [];
            this._lastGroup = null;
        }

        // Called after every change. `group` coalesces rapid same-context edits (e.g.
        // typing in one block) into a single undo step; `commit` is false when the change
        // itself came from an undo/redo restore so it doesn't create new history.
        scheduleSave(group, commit = true) {
            if (commit) this._commit(group);
            this.dirty = true;
            try { this.onChange(this.getMarkdown()); } catch (error) { /* ignore */ }
            this.onStatus("unsaved");
            clearTimeout(this.saveTimer);
            this.saveTimer = setTimeout(() => this.flush(), this.saveDelay);
        }

        // --- undo / redo ---

        _snapshot() {
            let caret = null;
            const active = document.activeElement;
            const el = active && active.closest ? active.closest(".pbe-block") : null;
            if (el && this.list.contains(el)) {
                const content = el.querySelector(".pbe-content");
                caret = { id: el.dataset.id, offset: content ? (getCaretOffset(content) ?? 0) : 0 };
            }
            return {
                blocks: this.blocks.map((block) => ({ ...block })),
                selectedIds: [...this.selectedIds],
                caret,
            };
        }

        _commit(group) {
            const now = Date.now();
            const snap = this._snapshot();
            const coalesce = group && group === this._lastGroup
                && (now - this._lastCommitTime) < 700 && this.undoStack.length > 0;
            if (coalesce) {
                this.undoStack[this.undoStack.length - 1] = snap;
            } else {
                this.undoStack.push(snap);
                if (this.undoStack.length > 200) this.undoStack.shift();
            }
            this.redoStack.length = 0;
            this._lastGroup = group || null;
            this._lastCommitTime = now;
        }

        _restore(snap) {
            this._closeBlockMenu();
            this.blocks = snap.blocks.map((block) => ({ ...block }));
            this.selectedIds = [...(snap.selectedIds || [])];
            this.renderAll();
            if (snap.caret) {
                this.focusBlock(snap.caret.id, snap.caret.offset);
            }
            this.scheduleSave(null, false); // reflect + autosave, but don't add history
        }

        undo() {
            if (this.undoStack.length <= 1) return;
            const current = this.undoStack.pop();
            this.redoStack.push(current);
            this._lastGroup = null;
            this._restore(this.undoStack[this.undoStack.length - 1]);
        }

        redo() {
            if (!this.redoStack.length) return;
            const next = this.redoStack.pop();
            this.undoStack.push(next);
            this._lastGroup = null;
            this._restore(next);
        }

        async flush() {
            clearTimeout(this.saveTimer);
            if (!this.dirty || this.saving) return;
            this.saving = true;
            this.dirty = false;
            this.onStatus("saving");
            try {
                const ok = await this.onSaveMarkdown(this.getMarkdown());
                this.onStatus(ok ? "saved" : "error");
                if (!ok) this.dirty = true;
            } catch (error) {
                this.onStatus("error");
                this.dirty = true;
            } finally {
                this.saving = false;
                if (this.dirty) this.scheduleSave(null, false);
            }
        }

        hasUnsavedChanges() {
            return this.dirty || this.saving;
        }
    }

    window.PlanBlockEditor = {
        mount(container, options) { return new PlanBlockEditor(container, options); },
        parseMarkdown,
        serializeBlocks,
    };
})();
