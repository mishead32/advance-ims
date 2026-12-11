// Small helpers used on every page.
(function () {
  // 3D tilt on company cards
  document.querySelectorAll("[data-tilt]").forEach((el) => {
    el.addEventListener("pointermove", (e) => {
      const r = el.getBoundingClientRect();
      const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5;
      el.style.transform = `rotateY(${x * 14}deg) rotateX(${-y * 12}deg) translateZ(10px)`;
    });
    el.addEventListener("pointerleave", () => { el.style.transform = ""; });
  });

  // animated counters
  document.querySelectorAll("[data-count]").forEach((el) => {
    const end = Number(el.dataset.count) || 0, dur = 900, t0 = performance.now();
    const dec = String(el.dataset.count).includes(".") ? 1 : 0;
    function step(t) {
      const p = Math.min(1, (t - t0) / dur), v = end * (1 - Math.pow(1 - p, 3));
      el.textContent = v.toFixed(dec);
      if (p < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  });

  // grow bars after load
  requestAnimationFrame(() => document.querySelectorAll("[data-w]").forEach((el) => { el.style.width = el.dataset.w; }));

  // file pickers with preview
  document.querySelectorAll(".upload input[type=file]").forEach((inp) => {
    inp.addEventListener("change", () => {
      const box = inp.closest(".upload"), f = inp.files[0];
      const name = box.querySelector(".fname"), img = box.parentElement.querySelector(".preview");
      if (!f) return;
      name.textContent = `${f.name} (${(f.size / 1024 / 1024).toFixed(2)} MB)`;
      box.style.borderColor = "#22c55e";
      if (img && f.type.startsWith("image/")) { img.src = URL.createObjectURL(f); img.style.display = "block"; }
      else if (img) { img.style.display = "none"; }
    });
  });

  // highlight filled quantity boxes + live count
  const counter = document.getElementById("filledCount");
  function refreshFilled() {
    let n = 0;
    document.querySelectorAll(".itemrow").forEach((row) => {
      const v = row.querySelector("input")?.value?.trim();
      row.classList.toggle("filled", !!v); if (v) n++;
    });
    if (counter) counter.textContent = n;
  }
  document.querySelectorAll(".itemrow input").forEach((i) => i.addEventListener("input", refreshFilled));
  refreshFilled();

  // filter item cards by name
  const f = document.getElementById("itemFilter");
  if (f) f.addEventListener("input", () => {
    const q = f.value.toLowerCase();
    document.querySelectorAll(".itemrow").forEach((r) => { r.style.display = r.dataset.name.includes(q) ? "" : "none"; });
  });

  // prevent double submit
  document.querySelectorAll("form[data-once]").forEach((fm) => fm.addEventListener("submit", () => {
    const b = fm.querySelector("button[type=submit]"); if (b) { b.disabled = true; b.textContent = "Saving..."; }
  }));
})();
