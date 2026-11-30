function showLineRange() {
  document.querySelectorAll(".source-line.in-range").forEach((line) => {
    line.classList.remove("in-range");
  });

  const range = /^#L([1-9][0-9]*)-L?([1-9][0-9]*)$/.exec(window.location.hash);
  if (!range) return;

  const first = document.getElementById("L" + range[1]);
  const last = Number(range[2]);
  const start = Number(range[1]);
  if (!first || !Number.isSafeInteger(last) || last < start) return;

  let line = first;
  for (let number = start; number <= last && line; number += 1) {
    line.classList.add("in-range");
    line = line.nextElementSibling;
  }
  first.scrollIntoView({block: "center"});
}

window.addEventListener("hashchange", showLineRange);
showLineRange();
