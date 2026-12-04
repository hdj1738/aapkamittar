const menuItems = [
  { id: '1', name: 'Espresso', price: 3.5 },
  { id: '2', name: 'Latte', price: 4.5 },
  { id: '3', name: 'Cappuccino', price: 4.0 }
];

function renderMenu() {
  const menuSection = document.getElementById('menu');
  menuItems.forEach(item => {
    const div = document.createElement('div');
    div.textContent = `${item.name} - $${item.price}`;
    menuSection.appendChild(div);
  });
}

document.addEventListener('DOMContentLoaded', () => {
  renderMenu();
});
