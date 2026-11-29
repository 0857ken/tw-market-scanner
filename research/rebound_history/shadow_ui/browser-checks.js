(() => {
  const payload = JSON.parse(document.getElementById("shadow-data").textContent);
  const expect = (pass, msg) => { if (!pass) throw new Error(msg); };
  const resize = () => expect(document.documentElement.scrollWidth <= window.innerWidth,
    "horizontal overflow at " + window.innerWidth + "px");
  const picker = document.getElementById("trading-day");
  const versions = document.getElementById("version");
  const choose = (element, value) => {
    element.value = value;
    element.dispatchEvent(new Event("change"));
  };
  const allButtons = [...document.querySelectorAll("[data-filter]")];
  const problems = [];
  document.addEventListener("securitypolicyviolation", event => problems.push(event.blockedURI));
  expect(getComputedStyle(document.querySelector(".metrics")).display === "grid", "CSS did not load");
  expect(picker.options.length === Object.keys(payload.dates).length, "trading-day count");
  for (const [day, keys] of Object.entries(payload.dates)) {
    choose(picker, day);
    expect(versions.options.length === keys.length, "version count");
    for (const key of keys) {
      choose(versions, key);
      const sample = payload.versions[key];
      for (const button of allButtons) {
        button.click();
        const displayed = [...document.querySelectorAll(".signal")];
        const state = button.dataset.filter;
        const expected = sample.signals.filter(sig => state === "ALL" || state === sig.state);
        expect(displayed.length === expected.length, "filter count " + state);
        displayed.forEach((item, i) => {
          const sig = expected[i];
          expect(item.dataset.key === sig.key && item.dataset.state === sig.state &&
            item.dataset.observed === JSON.stringify(sig.observed) &&
            item.textContent.includes(sig.threshold), "signal mismatch " + sig.key);
        });
        resize();
      }
      expect(document.querySelectorAll("#outcomes li").length === 7, "tracked horizon count");
      expect(document.querySelectorAll("#market-metrics dd").length === 4, "market field count");
      expect(document.querySelector("#market-metrics .metric:last-child dd").dataset.value ===
        String(sample.session.turnover), "turnover changed");
      expect(document.querySelectorAll(".eligibility dd").length === 3 &&
        document.querySelector(".formal-count strong").textContent === "0", "formal qualification");
      document.querySelectorAll("details").forEach(detail => { detail.open = true; });
      resize();
    }
  }
  choose(picker, Object.keys(payload.dates)[0]);
  allButtons[0].click();
  document.querySelectorAll(".trace > details").forEach(detail => { detail.open = false; });
  expect(performance.getEntriesByType("resource").length === 0, "unexpected resource load");
  expect(!problems.length, "CSP violation");
  return {width: window.innerWidth, dates: Object.keys(payload.dates).length,
    versions: Object.keys(payload.versions).length, requests: 0};
})()
