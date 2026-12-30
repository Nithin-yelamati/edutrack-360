// Year picker, QR code that follows the amount, plan picker on the first page, copy and confirm buttons.
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-autosubmit]")) e.target.form.submit();
});
document.addEventListener("submit", (e) => {
  const form = e.target;
  if (form.dataset.confirm && !confirm(form.dataset.confirm)) return e.preventDefault();
  if (form.hasAttribute("data-once")) {
    const button = form.querySelector("[type=submit]");
    setTimeout(() => (button.disabled = true));
  }
});
addEventListener("pageshow", () => document.querySelectorAll("[data-once] [type=submit]").forEach((b) => (b.disabled = false)));
document.addEventListener("click", async (e) => {
  const button = e.target.closest("[data-copy]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    button.textContent = "Copied";
  } catch {
    button.textContent = button.dataset.copy;
  }
});
document.querySelectorAll(".menu [aria-current], .tabs [aria-current]").forEach((a) => {
  a.parentElement.scrollLeft = a.offsetLeft - a.parentElement.offsetLeft - 20;
});
const rupees = (n) => "₹" + Number(n).toLocaleString("en-IN");

const qr = document.querySelector("[data-qr]");
const amount = document.querySelector("#id_amount");
if (qr && amount) {
  let timer;
  const draw = () => {
    const value = parseInt(amount.value, 10);
    const good = value > 0 && value <= Number(qr.dataset.max);
    qr.hidden = !good;
    document.querySelector("[data-qr-label]").textContent = good ? `Scan to pay ${rupees(value)}` : "Enter an amount up to the balance to see the QR code";
    if (good) qr.src = `${qr.dataset.qr}?amount=${value}`;
    const app = document.querySelector("[data-upi]");
    if (app) app.hidden = !good;
    if (app && good) {
      app.href = app.href.replace(/([?&]am=)[^&]*/, `$1${value}.00`);
      app.textContent = `Pay ${rupees(value)} in a UPI app`;
    }
  };
  amount.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(draw, 250); });
}

const source = document.getElementById("fee-data");
if (source) {
  const { classes, plans } = JSON.parse(source.textContent);
  const $ = (id) => document.getElementById(id);
  const make = (tag, text) => Object.assign(document.createElement(tag), { textContent: text });
  const list = (el, rows) => el.replaceChildren(...rows.map(([a, b]) => {
    const li = document.createElement("li");
    li.append(make("span", a), make("span", rupees(b)));
    return li;
  }));
  let cls = classes[0], plan = (plans.find((p) => /term/i.test(p.name)) || plans[0]).id;
  const draw = () => {
    $("pick-class").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b.value == cls.id));
    $("pick-plan").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b.value == plan));
    $("total").textContent = rupees(cls.total);
    $("for-class").textContent = `for the year in ${/^\d/.test(cls.name) ? "Class " : ""}${cls.name}`;
    list($("fee-lines"), cls.fees);
    $("optional").hidden = !cls.optional.length;
    list($("optional-lines"), cls.optional);
    const rows = cls.plans[plan];
    $("due-count").textContent = rows.length === 1 ? "One payment" : `${rows.length} payments`;
    $("due-lines").replaceChildren(...rows.map(([label, due, sum]) => {
      const li = document.createElement("li"), left = document.createElement("span"), sub = make("span", `by ${due}`);
      sub.className = "sub";
      left.append(label, sub);
      li.append(left, make("span", rupees(sum)));
      return li;
    }));
    $("admission").textContent = cls.admission ? `New students also pay ${rupees(cls.admission)} once, for admission.` : "";
  };
  $("pick-class").onclick = (e) => { if (e.target.value) { cls = classes.find((c) => c.id == e.target.value); draw(); } };
  $("pick-plan").onclick = (e) => { if (e.target.value) { plan = Number(e.target.value); draw(); } };
  draw();
}

// ---------- parent messages ----------
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-all]")) {
    document.querySelectorAll(`input[name="${e.target.dataset.all}"]`).forEach((b) => (b.checked = e.target.checked));
  }
  document.querySelectorAll("[data-count]").forEach((el) => {
    el.textContent = document.querySelectorAll(`input[name="${el.dataset.count}"]:checked`).length;
  });
});
document.addEventListener("submit", (e) => {  // after WhatsApp opens in a new tab, come back to the answer buttons
  if (e.target.hasAttribute("data-opens")) setTimeout(() => location.reload(), 1200);
});

const writer = document.getElementById("template-data");
if (writer) {
  const all = JSON.parse(writer.textContent), $ = (id) => document.getElementById(id), langs = ["en", "te", "hi"];
  const draw = () => {
    const text = langs.map((k) => $(k).value).join(" ");
    document.querySelectorAll("[data-field]").forEach((el) => (el.hidden = !text.includes(`{${el.dataset.field}}`)));
    const only = $("language").value;
    langs.forEach((k) => (document.querySelector(`[data-lang=${k}]`).hidden = Boolean(only) && only !== k));
  };
  const fill = (id) => {
    const t = all.find((x) => x.id == id);
    if (t) langs.forEach((k) => ($(k).value = t[k]));
    draw();
  };
  const options = () => {
    const was = $("template").value;
    $("template").replaceChildren(new Option("Write my own", ""), ...all.filter((t) => t.category === $("category").value).map((t) => new Option(t.name, t.id)));
    $("template").value = [...$("template").options].some((o) => o.value === was) ? was : "";
  };
  $("category").onchange = () => { options(); const first = $("template").options[1]; $("template").value = first ? first.value : ""; fill($("template").value); };
  $("template").onchange = () => fill($("template").value);
  $("language").onchange = draw;
  langs.forEach((k) => $(k).addEventListener("input", draw));
  const start = writer.dataset.start;
  options();
  if (start) $("template").value = start;
  else if (!$("en").value && !$("te").value && !$("hi").value && $("template").options[1]) $("template").value = $("template").options[1].value;
  if (!$("en").value && !$("te").value && !$("hi").value) fill($("template").value);
  draw();
  $("find").addEventListener("input", () => {
    const q = $("find").value.trim().toLowerCase();
    document.querySelectorAll(".pick label").forEach((l) => (l.hidden = q && !l.textContent.toLowerCase().includes(q)));
  });
}

const queue = document.getElementById("queue-data");
if (queue) {  // WhatsApp Business: send the approved list one by one while this page is open
  const ids = JSON.parse(queue.textContent), state = document.getElementById("queue-state"), stop = document.getElementById("queue-stop");
  let stopped = false, ok = 0, bad = 0;
  stop.onclick = () => { stopped = true; stop.disabled = true; };
  document.getElementById("queue-start").onclick = async (e) => {
    e.target.hidden = true;
    stop.hidden = false;
    for (const id of ids) {
      if (stopped) break;
      try {
        const answer = await fetch(`/messages/${id}/send/`, { method: "POST", headers: { "X-Queue": "1", "X-CSRFToken": queue.dataset.csrf } });
        (await answer.json()).ok ? ok++ : bad++;
      } catch { bad++; }
      state.textContent = `${ok + bad} of ${ids.length} done${bad ? `, ${bad} with a problem` : ""}`;
    }
    location.reload();
  };
}

// ---------- attendance ----------
const roll = document.getElementById("roll");
if (roll) {
  const boxes = () => [...roll.querySelectorAll(".pupil")];
  const now = (p) => p.querySelector(".choice :checked")?.value;
  const set = (p, value) => { const r = p.querySelector(`.choice [value=${value}]`); if (r) r.checked = true; };
  const count = () => {
    const n = {};
    boxes().forEach((p) => {
      const v = now(p);
      n[v] = (n[v] || 0) + 1;
      p.querySelector("[type=time]").hidden = !["LATE", "LEFT"].includes(v);
      p.querySelector("[data-why]").hidden = v === "PRESENT";
    });
    document.querySelectorAll("[data-live]").forEach((el) => (el.textContent = n[el.dataset.live] || 0));
  };
  roll.addEventListener("change", count);
  document.querySelectorAll("[data-set]").forEach((b) => (b.onclick = () => {
    const ticked = boxes().filter((p) => p.querySelector("[data-pick]").checked);
    (b.dataset.who === "all" ? boxes() : ticked).forEach((p) => { set(p, b.dataset.set); p.querySelector("[data-pick]").checked = false; });
    count();
  }));
  count();
}

// ---------- marks: Enter moves down the column ----------
document.querySelector(".marks")?.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !e.target.matches("input")) return;
  e.preventDefault();
  const cell = e.target.closest("td"), next = cell.parentElement.nextElementSibling;
  next?.cells[cell.cellIndex]?.querySelector("input")?.focus();
});
document.querySelectorAll("[data-what]").forEach((s) => {
  const list = document.getElementById("some"), draw = () => (list.hidden = s.value !== "some");
  s.addEventListener("change", draw);
  draw();
});

// ---------- timetable builder: drag, or tap a subject and then a period ----------
const board = document.getElementById("board");
if (board) {
  const box = document.getElementById("ask"), say = box.querySelector("p"), yes = box.querySelector("[data-yes]"), no = box.querySelector("[data-no]");
  const ask = (text, question) => new Promise((done) => {
    say.textContent = text;
    yes.hidden = !question;
    no.textContent = question ? "Do not add" : "OK";
    yes.onclick = () => { box.close(); done(true); };
    no.onclick = () => box.close();
    box.onclose = () => done(false);
    box.showModal();
  });
  let held = null;  // {teaching} or {slot}
  const clear = () => { held = null; board.querySelectorAll(".on,.pick").forEach((x) => x.classList.remove("on", "pick")); };
  const send = async (data) => {
    let answer;
    try {
      answer = await (await fetch(board.dataset.url, { method: "POST", headers: { "X-CSRFToken": board.dataset.csrf }, body: JSON.stringify(data) })).json();
    } catch {
      return ask("Could not reach the site. Check the connection and try again.");
    }
    if (answer.why) return ask(answer.why);
    if (answer.ask?.length) return (await ask(`${answer.ask.join(" ")} Add it anyway?`, true)) ? send({ ...data, sure: true }) : null;
    const page = new DOMParser().parseFromString(await (await fetch(location.href)).text(), "text/html");
    document.getElementById("pieces").replaceWith(page.getElementById("pieces"));
    clear();
  };
  const what = (el) => (el.dataset.slot ? { slot: el.dataset.slot } : el.dataset.teaching ? { teaching: el.dataset.teaching } : null);
  const drop = (cell, item) => send({ ...item, day: cell.dataset.day, period: cell.dataset.period });
  board.addEventListener("dragstart", (e) => {
    const el = e.target.closest("[draggable=true]");
    if (!el) return;
    clear();
    held = what(el);
    e.dataTransfer.setData("text/plain", "class");
    e.dataTransfer.effectAllowed = "move";
  });
  board.addEventListener("dragover", (e) => { const c = e.target.closest("[data-day]"); if (c && held) { e.preventDefault(); c.classList.add("over"); } });
  board.addEventListener("dragleave", (e) => e.target.closest("[data-day]")?.classList.remove("over"));
  board.addEventListener("drop", (e) => {
    const c = e.target.closest("[data-day]");
    if (!c || !held) return;
    e.preventDefault();
    c.classList.remove("over");
    if (!(held.slot && held.slot === c.dataset.slot)) drop(c, held);
  });
  const edit = document.getElementById("edit");
  board.addEventListener("click", (e) => {
    const tile = e.target.closest(".tile"), cell = e.target.closest("[data-day]");
    if (tile) { const on = tile.classList.contains("on"); clear(); if (!on) { tile.classList.add("on"); held = what(tile); } return; }
    if (!cell) return;
    if (held && !cell.dataset.slot) return drop(cell, held);
    if (cell.dataset.slot) {
      clear();
      edit.dataset.slot = cell.dataset.slot; edit.dataset.day = cell.dataset.day; edit.dataset.period = cell.dataset.period;
      edit.querySelector("h3").textContent = cell.querySelector("b").textContent;
      edit.querySelector("[name=teacher]").value = cell.dataset.teacher;
      edit.querySelector("[name=room]").value = cell.dataset.room;
      edit.showModal();
    } else ask("Tap a subject on the list first, then tap a period.");
  });
  const { dataset: d } = edit;
  edit.querySelector("[data-save]").onclick = () => { edit.close(); send({ slot: d.slot, day: d.day, period: d.period, teacher: edit.querySelector("[name=teacher]").value, room: edit.querySelector("[name=room]").value }); };
  edit.querySelector("[data-move]").onclick = () => { edit.close(); clear(); held = { slot: d.slot }; board.querySelector(`[data-slot="${d.slot}"]`)?.classList.add("pick"); };
  edit.querySelector("[data-remove]").onclick = () => { edit.close(); send({ slot: d.slot, remove: true }); };
  edit.querySelector("[data-close]").onclick = () => edit.close();
}

// ---------- certificates ----------
const kinds = document.getElementById("cert-fields");
if (kinds) {
  const data = JSON.parse(kinds.textContent), type = document.getElementById("type"), language = document.getElementById("language");
  const draw = () => {
    const words = data[type.value] || {};
    [...language.options].forEach((o) => (o.disabled = !words[o.value]));
    if (!words[language.value]) language.value = Object.keys(words)[0];
    document.querySelectorAll("[data-need]").forEach((el) => (el.hidden = !(words[language.value] || []).includes(el.dataset.need)));
  };
  type.onchange = language.onchange = draw;
  draw();
  document.getElementById("find").addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase();
    document.querySelectorAll(".pick label").forEach((l) => (l.hidden = q && !l.textContent.toLowerCase().includes(q)));
  });
}
const studio = document.getElementById("studio");
if (studio) {  // the preview follows the design as it is changed
  let timer;
  const show = async () => {
    const answer = await fetch(studio.dataset.preview, { method: "POST", body: new FormData(studio) });
    if (!answer.ok) return;
    const frame = document.getElementById("preview"), old = frame.src;
    frame.src = `${URL.createObjectURL(await answer.blob())}#toolbar=0&view=FitH`;
    if (old.startsWith("blob:")) URL.revokeObjectURL(old.split("#")[0]);
  };
  studio.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(show, 600); });
  studio.addEventListener("click", (e) => {
    const field = e.target.closest("[data-insert]");
    if (!field) return;
    const box = document.getElementById(`id_${document.getElementById("show").value}`);
    box.setRangeText(field.dataset.insert, box.selectionStart, box.selectionEnd, "end");
    box.focus();
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
  show();
}
