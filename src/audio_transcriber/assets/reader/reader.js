/* Reading view for Notes and Summary.
 *
 * The app passes each document as data: HTML it has already rebuilt from Markdown with
 * only plain text tags (no scripts, attributes, styles or outside links), and the
 * formulas as separate strings. KaTeX typesets each formula without trust or macros
 * that load anything; a formula it cannot read shows its source instead. Clicking a
 * play link in Notes is reported to the app as a console message it checks against the
 * recording on screen.
 */
"use strict";
(function () {
  var current = -1;
  var OPTIONS = {
    throwOnError: true,
    trust: false,
    strict: "ignore",
    maxSize: 20,
    maxExpand: 500,
    output: "htmlAndMathml"
  };

  function applyTheme(theme) {
    if (!theme) {
      return;
    }
    var style = document.documentElement.style;
    Object.keys(theme).forEach(function (key) {
      var value = theme[key];
      if (/^--[a-z-]+$/.test(key) && typeof value === "string" && value.length < 200) {
        style.setProperty(key, value);
      }
    });
  }

  function typeset(article, formulas) {
    var failures = 0;
    var spans = article.querySelectorAll("span.math");
    spans.forEach(function (span) {
      var formula = formulas[Number(span.getAttribute("data-i"))];
      if (!formula) {
        return;
      }
      try {
        var options = Object.assign({ displayMode: formula.display === true }, OPTIONS);
        katex.render(String(formula.tex), span, options);
      } catch (error) {
        failures += 1;
        span.className = "math-source";
        span.textContent = String(formula.source);
        span.title = "This formula could not be typeset, so its source is shown.";
      }
    });
    return { formulas: spans.length, failures: failures };
  }

  window.atxTheme = applyTheme;

  window.atxRender = function (payload) {
    current = payload.gen;
    applyTheme(payload.theme);
    document.body.className = payload.summary ? "summary" : "";
    var article = document.getElementById("doc");
    article.innerHTML = payload.html;
    var result = { gen: current, formulas: 0, failures: 0 };
    if (typeof katex === "undefined") {
      result.failures = -1;
    } else {
      var counts = typeset(article, payload.math || []);
      result.formulas = counts.formulas;
      result.failures = counts.failures;
    }
    var room = document.documentElement.scrollHeight - window.innerHeight;
    window.scrollTo(0, Math.max(0, room * (Number(payload.scroll) || 0)));
    return JSON.stringify(result);  // Qt hands back strings and numbers, not objects.
  };

  function play(link) {
    var seconds = link.getAttribute("data-seek");
    if (seconds !== null) {
      console.log("atx:seek:" + current + ":" + seconds);
    }
  }

  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("a.play");
    if (link) {
      event.preventDefault();
      play(link);
    }
  });
  document.addEventListener("keydown", function (event) {
    var link = event.target.closest && event.target.closest("a.play");
    if (link && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      play(link);
    }
  });
  document.addEventListener("dragstart", function (event) {
    event.preventDefault();
  });
})();
