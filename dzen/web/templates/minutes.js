(() => {
  const box = document.getElementById('minutes');
  if (!box) return;
  const fields = [...box.querySelectorAll('input')];
  const result = box.querySelector('output');
  const format = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2});
  function calculate() {
    if (fields.some(field => !field.validity.valid)) {
      result.textContent = 'Для каждой группы укажите минуты от 0 до 1440 с точностью до сотых.';
      return;
    }
    const total = fields.reduce((sum, field) => sum + Math.round(field.valueAsNumber * 100), 0);
    result.textContent = total > 144000
      ? 'Сумма превышает сутки. Проверьте пересечения и единицы времени.'
      : 'Активное время за смену — ' + format.format(total / 100) + ' мин.';
  }
  box.addEventListener('input', calculate);
  box.querySelector('button').addEventListener('click', () => {
    fields.forEach(field => { field.value = ''; });
    result.textContent = 'Укажите минуты по журналу. Для пустой группы введите 0.';
    fields[0].focus();
  });
})();
