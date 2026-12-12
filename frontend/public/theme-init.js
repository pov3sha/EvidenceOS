try {
  var s = localStorage.getItem("color-scheme");
  if (s === "light" || s === "dark") {
    var m = document.querySelector('meta[name="color-scheme"]');
    if (m) m.setAttribute("content", s);
  }
} catch (e) {}

