const techniqueCards = [...document.querySelectorAll("[data-technique-card]")];

function setOpenCard(activeCard) {
  for (const card of techniqueCards) {
    const isOpen = card === activeCard;
    const toggle = card.querySelector(".technique-toggle");
    const examples = card.querySelector(".technique-examples");

    card.dataset.open = String(isOpen);
    toggle.setAttribute("aria-expanded", String(isOpen));
    examples.hidden = !isOpen;
  }
}

for (const card of techniqueCards) {
  card.querySelector(".technique-toggle").addEventListener("click", () => {
    const toggle = card.querySelector(".technique-toggle");
    const topBefore = toggle.getBoundingClientRect().top;
    setOpenCard(card.dataset.open === "true" ? null : card);
    // Keep the activated control in view when an earlier card collapses.
    window.scrollBy(0, toggle.getBoundingClientRect().top - topBefore);
  });
}

const answersSection = document.querySelector(".answer-section");
const moreAnswersButton = answersSection.querySelector(".more-answers");
const moreAnswersList = document.querySelector("#more-answers-list");

moreAnswersButton.addEventListener("click", () => {
  const isExpanded = moreAnswersButton.getAttribute("aria-expanded") === "true";
  moreAnswersButton.setAttribute("aria-expanded", String(!isExpanded));
  answersSection.dataset.expanded = String(!isExpanded);
  moreAnswersList.hidden = isExpanded;
  moreAnswersButton.querySelector("span").textContent = isExpanded ? "查看更多" : "收起";
});
