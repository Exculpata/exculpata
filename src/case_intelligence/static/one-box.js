/* Reuse the existing readiness poll; native forms retain keyboard/no-script use. */
(() => {
  const onWorkbenchEvent = (name, handler) => {
    window.addEventListener(`exculpata:${name}`, handler);
    window.addEventListener(`recordbench:${name}`, handler);
  };
  const form = document.querySelector("[data-one-box-form]");
  if (!form || form.dataset.readOnly === "true") return;
  document.addEventListener("keydown", (event) => {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey
        || event.target.matches("input, textarea, select, [contenteditable]") || form.elements.question.disabled) return;
    event.preventDefault();
    form.elements.question.focus();
  });
  const hint = document.querySelector("[data-one-box-readiness-hint]");
  onWorkbenchEvent("readiness", (event) => {
    const readiness = event.detail;
    if (!readiness) return;
    form.querySelectorAll("input[name=question], button[type=submit]").forEach((control) => {
      control.disabled = readiness.can_query !== true;
    });
    if (!hint) return;
    hint.hidden = readiness.can_query === true && !readiness.partial_query;
    hint.textContent = readiness.partial_query ? readiness.coverage_notice
      : readiness.state === "preparing" ? "Questions will be available when active preparation finishes."
      : readiness.guidance;
  });
})();
