
(function () {
  var btn = document.getElementById("agentRun");
  var steps = document.getElementById("agentSteps");
  var answer = document.getElementById("agentAnswer");
  var LABELS = {
    geocode: "Located an address",
    calculate_center: "Found the fair midpoint",
    group_taste_rank: "Ranked venues by everyone's taste (Qloo)",
    search_poi: "Searched nearby places",
    generate_recommendation: "Drafted recommendations"
  };
  function esc(t) {
    return t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  btn.addEventListener("click", async function () {
    var payload = JSON.parse(document.getElementById("agentPayload").textContent);
    btn.disabled = true;
    var phases = ["Locating everyone...", "Finding the fair midpoint...",
      "Asking Qloo how each person would rank nearby places...", "Writing its answer..."];
    var phase = 0;
    var spin = function () {
      btn.innerHTML = "<i class='bx bx-loader-alt bx-spin'></i>" + phases[Math.min(phase++, phases.length - 1)];
    };
    spin();
    var timer = setInterval(spin, 14000);
    steps.hidden = true;
    answer.hidden = true;
    try {
      var res = await fetch("/api/find_meetspot_agent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      var data = await res.json();
      if (!data.success || !data.recommendation) throw new Error("no answer");
      steps.innerHTML = (data.tool_trace || []).map(function (s) {
        var icon = s.ok ? "bx-check-circle" : "bx-x-circle";
        return "<li class='" + (s.ok ? "ok" : "fail") + "'><i class='bx " + icon + "'></i>" +
          esc(LABELS[s.tool] || s.tool) + "</li>";
      }).join("");
      steps.hidden = !steps.innerHTML;
      answer.innerHTML = esc(data.recommendation)
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/\n/g, "<br>");
      answer.hidden = false;
      btn.innerHTML = "<i class='bx bx-revision'></i>Ask again";
    } catch (e) {
      answer.textContent = "The agent could not finish this time. Try again in a minute.";
      answer.hidden = false;
      btn.innerHTML = "<i class='bx bx-play-circle'></i>Ask the agent";
    }
    clearInterval(timer);
    btn.disabled = false;
  });
})();
