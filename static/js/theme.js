/* Sets the theme before the page paints, so a dark-mode user never sees a
   white flash. A classic script (not a module) so it runs at once. The
   saved choice is light, dark or system; system follows the computer. */
(function () {
  var KEY = "athena-lite-theme";
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function resolve(choice) {
    if (choice === "light" || choice === "dark") return choice;
    return media && media.matches ? "dark" : "light";
  }

  function apply(choice) {
    document.documentElement.dataset.theme = resolve(choice);
    document.documentElement.dataset.themeChoice = choice || "system";
  }

  var saved = null;
  try { saved = window.localStorage.getItem(KEY); } catch (e) { saved = null; }
  apply(saved || "system");

  if (media && media.addEventListener) {
    media.addEventListener("change", function () {
      apply(document.documentElement.dataset.themeChoice);
    });
  }

  window.__athenaTheme = {
    set: function (choice) {
      try { window.localStorage.setItem(KEY, choice); } catch (e) { /* private mode */ }
      apply(choice);
    },
    get: function () { return document.documentElement.dataset.themeChoice || "system"; },
  };
})();
