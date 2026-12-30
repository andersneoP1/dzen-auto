// Изолированный стенд. Обмен с диском только через выбор файлов и сохранение JSON.
"use strict";
const byId = id => document.getElementById(id);
const article = document.querySelector("article");
const details = document.querySelector("details");
const statusLine = document.querySelector("output");
const blocks = [];
const element = (parent, tag, text = "") => {
  const child = document.createElement(tag);
  child.textContent = text;
  parent.append(child);
  return child;
};

async function digest(file) {
  const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join("");
}

function render(part, file, separate) {
  const {kind, text} = part;
  let node;
  if (kind === "image") {
    node = element(article, "figure");
    node.dataset.role = part.role;
    const image = element(node, "img");
    image.alt = text;
    image.src = URL.createObjectURL(file);
    element(node, "figcaption", text);
  } else if (kind === "list_item") {
    let list = article.lastElementChild;
    if (list?.tagName !== "UL") list = element(article, "ul");
    node = element(list, "li", text);
  } else if (kind === "quote") {
    if (separate) details.hidden = false;
    node = element(separate ? details : article, "blockquote");
    element(node, "span", text);
    node.append(" ");
    element(node, "a", "Источник").setAttribute("href", part.url);
  } else if (kind === "cta") {
    node = element(article, "p");
    element(node, "a", text).setAttribute("href", part.url);
  } else {
    node = element(article, kind === "heading" ? "h2" : "p", text);
  }
  node.dataset.kind = kind;
}

byId("create").onclick = () => {
  byId("start").hidden = true;
  byId("edit").hidden = false;
};
byId("kind").onchange = () => {
  const kind = byId("kind").value;
  byId("link").hidden = !["cta", "quote"].includes(kind);
  byId("media").hidden = kind !== "image";
};
byId("insert").onclick = async () => {
  const part = {kind: byId("kind").value, text: byId("text").value};
  const file = byId("file").files[0];
  if (!byId("link").hidden) part.url = byId("url").value;
  if (part.kind === "image") {
    part.role = byId("role").value;
    part.sha256 = await digest(file);
  }
  render(part, file, byId("separate").checked);
  blocks.push(part);
  byId("text").value = byId("url").value = byId("file").value = "";
  statusLine.textContent = "Блоков " + blocks.length;
};
byId("save").onclick = () => {
  const when = byId("when").value;
  const draft = {
    title: byId("title").value,
    description: byId("intro").value,
    schema_version: byId("separate").checked ? 2 : 1,
    scheduled_msk: when.length === 16 ? when + ":00" : when,
    blocks,
  };
  const link = document.createElement("a");
  link.download = "draft.json";
  link.href = URL.createObjectURL(new Blob([JSON.stringify(draft)], {type: "application/json"}));
  link.click();
  byId("save").disabled = true;
};
byId("open").onchange = async event => {
  const files = new Map(Array.from(event.target.files, file => [file.name, file]));
  try {
    const draft = JSON.parse(await files.get("draft.json").text());
    byId("start").hidden = true;
    element(article, "h1", draft.title);
    element(article, "p", draft.description).dataset.kind = "intro";
    document.querySelector("time").textContent = draft.scheduled_msk;
    for (const part of draft.blocks) {
      const file = files.get(part.role + ".webp");
      if (part.kind === "image" && await digest(file) !== part.sha256) throw Error();
      render(part, file, draft.schema_version === 2);
    }
    statusLine.textContent = "Открыт локальный черновик";
  } catch {
    statusLine.textContent = "Не удалось открыть файлы";
  }
};
