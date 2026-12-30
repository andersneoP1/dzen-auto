"use strict";

const all = (selector, root = document) => Array.from(root.querySelectorAll(selector));

for (const opener of all("[data-open]")) {
  const panel = document.getElementById(opener.dataset.open);
  opener.setAttribute("aria-haspopup", "dialog");
  opener.setAttribute("aria-controls", panel.id);
  opener.addEventListener("click", () => {
    opener.closest("dialog")?.close();
    opener.focus({preventScroll:true});
    panel.showModal();
    panel.querySelector("input")?.focus();
  });
}

for (const panel of all("dialog")) {
  panel.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      e.preventDefault();
      panel.close();
    }
  });
  panel.querySelector(".close").addEventListener("click", () => panel.close());
  for (const link of all("a", panel)) link.addEventListener("click", () => panel.close());
  panel.addEventListener("click", e => {
    if (e.target !== panel) return;
    const rect = panel.getBoundingClientRect();
    if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) panel.close();
  });
}

const search = document.querySelector("#search input");
const normalize = s => s.toLowerCase().replaceAll("ё", "е").replaceAll("-", " ");
search.addEventListener("input", () => {
  const words = normalize(search.value).trim().split(/\s+/);
  const hits = all(".results a");
  for (const hit of hits) {
    const source = normalize(hit.textContent + " " + hit.dataset.text);
    hit.hidden = !words.every(w => source.includes(w));
  }
  document.querySelector(".results p").hidden = hits.some(h => !h.hidden);
});

const buttons = all("[data-filter]");
for (const button of buttons) {
  button.addEventListener("click", () => {
    for (const b of buttons) b.setAttribute("aria-pressed", String(b === button));
    let count = 0;
    for (const card of all(".card")) {
      card.hidden = Boolean(button.dataset.filter && button.dataset.filter !== card.dataset.category);
      if (!card.hidden) count++;
    }
    document.querySelector("sup").textContent = count;
    window.ScrollTrigger?.refresh();
  });
}

if (window.gsap && window.ScrollTrigger) {
  gsap.registerPlugin(ScrollTrigger);
  const media = gsap.matchMedia();
  media.add("(prefers-reduced-motion: no-preference)", () => {
    gsap.from(".intro", {y: 9, opacity: .76, ease: "power2.out", duration: .39});
    gsap.from(".hero-art", {opacity: .83, ease: "power1.out", duration: .38});
  });
  media.add("(min-width: 900px) and (prefers-reduced-motion: no-preference)", () => {
    const photo = document.querySelector(".detail img");
    if (photo) gsap.fromTo(photo, {scale: 1.055}, {
      scale: 1, ease: "none", scrollTrigger: {trigger: photo.parentElement, start: "top bottom", end: "bottom 30%", scrub: .35}
    });
  });
}
