/* Небольшие улучшения интерфейса.
   Важно: основная логика работает и без JS — все действия это обычные POST-формы,
   поэтому интерфейс не ломается, если скрипт не загрузился. */

document.addEventListener("DOMContentLoaded", function () {
  // 1. Подтверждение для «опасных» кнопок (сброс прогресса, сброс адаптации)
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var text = form.getAttribute("data-confirm");
      if (text && !window.confirm(text)) {
        event.preventDefault();
      }
    });
  });

  // 2. Защита от двойного клика: после отправки блокируем кнопку
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) {
        return;
      }
      var button = form.querySelector("button[type=submit]");
      if (!button) {
        return;
      }
      // setTimeout — чтобы сама форма успела отправиться
      window.setTimeout(function () {
        button.disabled = true;
        button.textContent = "…";
      }, 0);
    });
  });

  // 3. Сообщение об успехе плавно исчезает через 8 секунд
  var flash = document.querySelector(".flash--ok");
  if (flash) {
    window.setTimeout(function () {
      flash.style.transition = "opacity .4s";
      flash.style.opacity = "0";
      window.setTimeout(function () {
        flash.remove();
      }, 400);
    }, 8000);
  }
});
