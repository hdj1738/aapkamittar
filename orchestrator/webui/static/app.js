/* CAT cognitive-core web UI — vanilla, read-only, no external assets.
 *
 * Every view calls a GET route on the same API the CLI uses; a failed call
 * renders an error row instead of throwing, so a broken tab never breaks
 * the page.
 */
(function () {
  "use strict";

  var ROUTES = {
    runs: "/api/runs",
    episodes: "/api/episodes",
    lessons: "/api/lessons",
    memories: "/api/memories",
    models: "/api/models",
    stats: "/api/cognition/stats"
  };

  var panel = document.getElementById("panel");
  var tabs = document.getElementById("tabs");
  var current = "runs";

  function text(value) {
    return value === null || value === undefined ? "" : String(value);
  }

  function row(cells) {
    return "<tr>" + cells.map(function (cell) {
      return "<td>" + text(cell) + "</td>";
    }).join("") + "</tr>";
  }

  function table(headers, rows) {
    if (!rows.length) {
      return "<p class='dim'>nothing recorded yet</p>";
    }
    return "<table><thead><tr>" + headers.map(function (head) {
      return "<th>" + text(head) + "</th>";
    }).join("") + "</tr></thead><tbody>" + rows.join("") + "</tbody></table>";
  }

  function verdictOf(run) {
    // The run row carries state; the verdict lives in its persisted report.
    return (run.report && run.report.verdict) || run.state || "";
  }

  function renderRuns(data) {
    var runs = data.runs || [];
    return table(
      ["run", "task", "state", "verdict"],
      runs.map(function (run) {
        return row([run.run_id, run.task, run.state, verdictOf(run)]);
      })
    );
  }

  function renderEpisodes(data) {
    return table(
      ["episode", "run", "outcome", "signature", "summary"],
      data.map(function (item) {
        return row([item.episode_id, item.run_id, item.outcome, item.signature, item.summary]);
      })
    );
  }

  function renderLessons(data) {
    return table(
      ["lesson", "status", "signature", "confidence", "samples"],
      data.map(function (item) {
        return row([item.lesson_id, item.status, item.signature,
          Number(item.confidence || 0).toFixed(2), item.sample_size || 0]);
      })
    );
  }

  function renderMemories(data) {
    var semantic = table(
      ["fact", "signature", "statement", "confidence"],
      (data.semantic || []).map(function (item) {
        return row([item.fact_id, item.signature, item.statement,
          Number(item.confidence || 0).toFixed(2)]);
      })
    );
    var procedural = table(
      ["strategy", "signature", "trigger", "steps"],
      (data.procedural || []).map(function (item) {
        return row([item.strategy_id, item.signature, item.trigger,
          (item.steps || []).join(" → ")]);
      })
    );
    return "<h2>semantic</h2>" + semantic + "<h2>procedural</h2>" + procedural;
  }

  function renderModels(data) {
    return table(
      ["model", "version", "status", "implementation", "promoted by"],
      data.map(function (item) {
        return row([item.model_name, item.version, item.status,
          item.implementation, item.promoted_by || ""]);
      })
    );
  }

  function renderStats(data) {
    var rows = [
      row(["episodes", data.episodes]),
      row(["experiences", data.experiences]),
      row(["models", data.models]),
      row(["active models", data.active_models])
    ];
    (data.signatures || []).forEach(function (signature) {
      rows.push(row(["signature", signature.signature + " — " +
        signature.successes + "/" + signature.total + " succeeded"]));
    });
    return table(["metric", "value"], rows);
  }

  var RENDERERS = {
    runs: renderRuns,
    episodes: renderEpisodes,
    lessons: renderLessons,
    memories: renderMemories,
    models: renderModels,
    stats: renderStats
  };

  function show(name) {
    current = name;
    Array.prototype.forEach.call(tabs.querySelectorAll(".tab"), function (button) {
      button.classList.toggle("is-active", button.getAttribute("data-tab") === name);
    });
    panel.textContent = "loading…";
    fetch(ROUTES[name], { headers: { "Accept": "application/json" } })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        panel.innerHTML = RENDERERS[name](data);
      })
      .catch(function (error) {
        panel.innerHTML = "<p class='error'>could not load " + name + ": " +
          text(error.message) + "</p>";
      });
  }

  tabs.addEventListener("click", function (event) {
    var name = event.target.getAttribute("data-tab");
    if (name && ROUTES[name]) {
      show(name);
    }
  });

  show(current);
})();