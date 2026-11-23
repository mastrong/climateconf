
/* Load header logo */
fetch("/static/vc-logo.svg")
  .then(r => r.text())
  .then(svg => {
    const node = new DOMParser().parseFromString(svg, "image/svg+xml").documentElement;
    const slot = document.getElementById("vcLogoHeader");
    if (slot) slot.appendChild(node.cloneNode(true));
  });

/* Speakers: when the last card sits alone on its row, centre it at the width of
   the others. Reads the grid's real column count, so it needs no breakpoint. */
function syncOrphanSpeakerWidth() {
  const grid = document.querySelector('#speakers .speakers-grid');
  if (!grid) return;
  const cards = grid.querySelectorAll('.speaker');
  if (!cards.length) return;
  const orphan = cards[cards.length - 1];
  orphan.style.gridColumn = '';
  orphan.style.justifySelf = '';
  orphan.style.maxWidth = '';
  // auto-fit reports collapsed empty tracks as 0px; count only real columns
  const cols = getComputedStyle(grid).gridTemplateColumns.split(' ').filter(t => parseFloat(t) > 0).length;
  if (cols > 1 && cards.length > 1 && cards.length % cols === 1) {
    orphan.style.gridColumn = '1 / -1';
    orphan.style.justifySelf = 'center';
    orphan.style.maxWidth = cards[0].offsetWidth + 'px';
  }
}

/* Nav state: --nav-h carries the nav's real height (the hero and the programme's
   sticky day bar sit below it); .scrolled switches a hero page's transparent
   nav to the frosted bar once the page has scrolled past 40px. */
(function () {
  const nav = document.querySelector('.nav');
  if (!nav) return;
  const setHeight = () => document.documentElement.style.setProperty('--nav-h', nav.offsetHeight + 'px');
  const setScrolled = () => nav.classList.toggle('scrolled', window.scrollY > 40);
  setHeight();
  setScrolled();
  window.addEventListener('resize', setHeight);
  window.addEventListener('load', setHeight);
  window.addEventListener('scroll', setScrolled, { passive: true });
})();

/* Navbar */
function initNavbar() {
  const toggle = document.querySelector('.nav-toggle');
  const links = document.querySelector('.nav-links');
  if (!toggle || !links) return;
  toggle.addEventListener('click', () => {
    toggle.classList.toggle('active');
    links.classList.toggle('active');
  });
}

/* Committee modal: opens from a committee card by click, Enter or Space;
   closes with the close button, the backdrop or Escape, and hands focus back to the card. */
function initCommitteeModal() {
  const modal = document.getElementById("bioModal");
  const box = document.getElementById("bioContent");
  if (!modal || !box) return;
  const closeBtn = modal.querySelector(".close");
  let opener = null;

  const close = () => {
    if (modal.style.display !== "block") return;
    modal.style.display = "none";
    if (opener) opener.focus();
  };

  const open = card => {
    const h = document.createElement("h3");
    h.id = "bioTitle";
    h.textContent = card.querySelector("h4").textContent;
    const aff = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = card.querySelector("p").textContent;
    aff.appendChild(strong);
    const bio = document.createElement("p");
    bio.textContent = card.dataset.bio || "";
    box.replaceChildren(h, aff, bio);
    opener = card;
    modal.style.display = "block";
    if (closeBtn) closeBtn.focus();
  };

  if (closeBtn) closeBtn.addEventListener("click", close);
  modal.addEventListener("click", e => { if (e.target === modal) close(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") close(); });

  document.querySelectorAll(".committee_member").forEach(card => {
    card.addEventListener("click", () => open(card));
    card.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(card); }
    });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initCommitteeModal();

  initNavbar();
});


document.querySelectorAll('.dropdown-toggle').forEach(btn => {
  btn.addEventListener('click', e => {
    e.stopPropagation();
    const menu = btn.nextElementSibling;
    menu.style.display = menu.style.display === 'block' ? 'none' : 'block';
  });
});

// close dropdown if clicking outside
document.addEventListener('click', () => {
  document.querySelectorAll('.dropdown-menu').forEach(menu => {
    menu.style.display = 'none';
  });
});

document.addEventListener('DOMContentLoaded', () => {
  requestAnimationFrame(() => {
    requestAnimationFrame(syncOrphanSpeakerWidth);
  });
});

window.addEventListener('resize', syncOrphanSpeakerWidth);

