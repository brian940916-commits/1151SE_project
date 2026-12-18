(() => {
  const picker = document.querySelector('.map-picker');
  const form = picker.closest('form');
  const {floor, room_code: code} = form.elements;
  const name = form.elements.namedItem('name');
  const viewport = picker.querySelector('.map-scroll');
  const status = picker.querySelector('output');
  const submit = form.querySelector('button[type="submit"]');
  const available = new Map();

  function selectRoom() {
    const selected = available.get(code.value);
    for (const block of available.values()) {
      block.classList.toggle('is-selected', block === selected);
    }
    name.value = selected?.dataset.label || '';
    status.textContent = selected ? '已選取 ' + code.value :
      available.size ? '本層有 ' + available.size + ' 間教室可新增資料。' : '本層已無可新增的房號。';
    submit.disabled = !selected;
  }

  function draw() {
    const source = picker.querySelector(`template[data-level="${floor.value}"]`).content;
    const svg = source.querySelector('.map-scroll > svg').cloneNode(true);
    viewport.replaceChildren(svg);
    viewport.scrollLeft = 0;
    available.clear();
    code.replaceChildren(new Option('請選擇房號或點選平面圖', ''));
    for (const link of svg.querySelectorAll('a[data-room-id]')) {
      link.setAttribute('href', '/admin/spaces/' + link.dataset.roomId + '/edit');
      link.setAttribute('aria-label', '編輯 ' + link.getAttribute('aria-label'));
    }
    for (const block of svg.querySelectorAll('.map-block[data-code]:not(.linked)')) {
      available.set(block.dataset.code, block);
    }
    const codes = [...available.keys()].sort((a, b) => a.localeCompare(b, 'zh-TW', {numeric: true}));
    for (const value of codes) {
      code.add(new Option(value + ' · ' + available.get(value).dataset.label, value));
    }
    selectRoom();
  }

  viewport.addEventListener('click', event => {
    const block = event.target.closest('.map-block[data-code]:not(.linked)');
    if (!block || code.value === block.dataset.code) return;
    code.value = block.dataset.code;
    selectRoom();
  });
  floor.addEventListener('change', draw);
  code.addEventListener('change', selectRoom);
  draw();
})();
