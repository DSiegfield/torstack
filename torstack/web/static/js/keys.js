// Atalhos: / vai para a pesquisa da vista aberta, 1-4 mudam de vista, Esc dentro da pesquisa sai dela.
const typing = (target) =>
  target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName));

document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || document.querySelector("dialog[open]")) return;
  // só o campo da vista aberta tem tamanho
  const field = [...document.querySelectorAll("[data-field]")].find((each) => each.offsetParent);
  if (field && event.key === "Escape" && event.target === field) {
    if ("escapeClears" in field.dataset && field.value) {
      field.value = "";
      field.dispatchEvent(new Event("input", { bubbles: true }));
    }
    field.blur();
    return;
  }
  if (typing(event.target)) return;
  if (event.key === "/" && field) {
    event.preventDefault();
    field.focus();
    field.select();
  } else if (/^[1-4]$/.test(event.key)) {
    document.querySelector(`[data-tab="${event.key}"]`).click();
  }
});
