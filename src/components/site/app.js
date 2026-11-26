document.addEventListener('DOMContentLoaded', () => {
  const button = document.getElementById('countBtn');
  const span = document.getElementById('clickCount');
  let count = 0;
  button.addEventListener('click', () => {
    count += 1;
    span.textContent = `Clicks: ${count}`;
  });
});