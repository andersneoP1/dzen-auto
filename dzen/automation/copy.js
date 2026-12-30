// Буфер обмена меняется только по нажатию. Содержимое буфера не читаем.
"use strict";
const article = document.querySelector("article");
const output = document.querySelector("output");

function transferBody() {
  const copy = article.cloneNode(true);
  copy.querySelector("h1").remove();
  for (const figure of copy.querySelectorAll("figure")) {
    const marker = document.createElement("p");
    marker.textContent = "[Вставить " + figure.dataset.role + ".webp]";
    figure.replaceWith(marker);
  }
  const sources = document.querySelectorAll("details a");
  if (sources.length) {
    const title = document.createElement("h2");
    title.textContent = "Источники";
    copy.append(title);
    for (const link of sources) {
      const row = document.createElement("p");
      const source = link.cloneNode(true);
      source.textContent = source.getAttribute("href");
      row.append(source);
      copy.append(row);
    }
  }
  const plain = Array.from(copy.children, node => {
    if (node.tagName === "UL") return Array.from(node.children, li => "• " + li.textContent).join("\n");
    const link = node.querySelector("a");
    if (node.tagName === "BLOCKQUOTE") return "«" + node.querySelector("span").textContent + "»\n" + link.getAttribute("href");
    if (node.classList.contains("cta")) return node.textContent + "\n" + link.getAttribute("href");
    return node.textContent;
  }).join("\n\n");
  return {plain, html: copy.innerHTML};
}

async function copyField(field) {
  if (field === "body") {
    const {plain, html} = transferBody();
    if (window.ClipboardItem && navigator.clipboard.write) {
      try {
        await navigator.clipboard.write([new ClipboardItem({
          "text/plain": new Blob([plain], {type: "text/plain"}),
          "text/html": new Blob([html], {type: "text/html"}),
        })]);
        return "Текст скопирован. Проверьте оформление.";
      } catch {
        // Некоторые браузеры допускают только обычный текст.
      }
    }
    await navigator.clipboard.writeText(plain);
    return "Текст скопирован без оформления.";
  }
  const text = field === "title" ? article.querySelector("h1").textContent
    : field === "url" ? article.querySelector(".cta a").getAttribute("href")
    : article.querySelector('[data-role="' + field + '"] figcaption').textContent;
  await navigator.clipboard.writeText(text);
  return "Скопировано";
}
for (const button of document.querySelectorAll("button[data-copy]")) {
  button.addEventListener("click", async () => {
    try {
      output.textContent = await copyField(button.dataset.copy);
    } catch {
      output.textContent = "Буфер недоступен. Выделите текст вручную.";
    }
  });
}
