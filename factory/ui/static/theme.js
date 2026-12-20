// Apply the saved theme before styles load, so the page never flashes the other one.
(() => {
  let theme = "light";
  try { if (localStorage.getItem("factory.theme") === "dark") theme = "dark"; } catch { /* private storage */ }
  document.documentElement.dataset.theme = theme;
  try { if (localStorage.getItem("factory.navCollapsed")) document.documentElement.classList.add("nav-collapsed"); } catch { /* */ }
})();
