/* BIM_GO · 作者：刘志海 · lzh11233@163.com */
/* BIM_GO · 底部分体仪表坞 + 右侧面板交互（v3.9.0 方案 B；v3.0 玻璃拟态重构）
 * 只负责浮层切换与面板折叠；功能控件仍由 app.js 按 ID 绑定。
 */
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }

  function initDock() {
    var dock = $('dock');
    if (!dock) return;
    var flyouts = Array.prototype.slice.call(document.querySelectorAll('.flyout'));

    function showFly(id) {
      flyouts.forEach(function (f) { f.classList.toggle('open', f.id === id); });
      dock.querySelectorAll('.tool[data-fly]').forEach(function (b) {
        b.classList.toggle('active', b.getAttribute('data-fly') === id);
      });
    }

    dock.querySelectorAll('.tool[data-fly]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-fly');
        var target = $(id);
        var isOpen = target && target.classList.contains('open');
        showFly(isOpen ? '' : id);   // 再点一次关闭
      });
    });

    // 浮层关闭按钮
    document.querySelectorAll('.flyout .x[data-close]').forEach(function (x) {
      x.addEventListener('click', function () { showFly(''); });
    });

    // 浮层拖拽 + 复位（v3.5.4）：标题栏按住可拖，复位按钮回默认位置
    initFlyoutDrag(flyouts);

    // 点击 3D 视口空白处关闭浮层（不误伤控件）
    var viewport = $('viewport');
    if (viewport) viewport.addEventListener('pointerdown', function (e) {
      if (e.target === viewport || e.target.id === 'canvas3d') showFly('');
    });
  }

  // 浮层拖拽 + 复位：标题栏可拖动浮层，复位按钮回到默认居中位置
  function initFlyoutDrag(flyouts) {
    flyouts.forEach(function (fly) {
      var head = fly.querySelector('h3');
      if (!head) return;

      // 动态插入复位按钮（放在关闭按钮前）
      var reset = document.createElement('span');
      reset.className = 'fly-reset';
      reset.title = '复位浮层位置';
      reset.textContent = '⟲';
      var closeBtn = head.querySelector('.x[data-close]');
      if (closeBtn) head.insertBefore(reset, closeBtn);
      else head.appendChild(reset);

      var dx = 0, dy = 0, dragging = false, sx = 0, sy = 0;

      // 位移写入 CSS 变量，由样式表的 transform 叠加（open/closed 的 Y 基准差不受影响）
      function applyTransform() {
        fly.style.setProperty('--fdx', dx + 'px');
        fly.style.setProperty('--fdy', dy + 'px');
      }

      // 只在标题栏（非按钮）按下时开始拖
      head.addEventListener('pointerdown', function (e) {
        if (e.target.classList.contains('x') || e.target.classList.contains('fly-reset')) return;
        dragging = true; sx = e.clientX - dx; sy = e.clientY - dy;
        fly.classList.add('dragging');
        document.body.classList.add('flyout-dragging');   // 拖拽期间禁用 canvas 拾取，避免误转模型
        try { head.setPointerCapture(e.pointerId); } catch (err) {}
        e.preventDefault(); e.stopPropagation();
      });
      head.addEventListener('pointermove', function (e) {
        if (!dragging) return;
        dx = e.clientX - sx; dy = e.clientY - sy;
        applyTransform();
        e.stopPropagation();
      });
      function endDrag(e) {
        if (!dragging) return;
        dragging = false; fly.classList.remove('dragging');
        document.body.classList.remove('flyout-dragging');
        try { head.releasePointerCapture(e.pointerId); } catch (err) {}
        e.stopPropagation();
      }
      head.addEventListener('pointerup', endDrag);
      head.addEventListener('pointercancel', endDrag);

      // 复位：清零偏移，回默认居中
      reset.addEventListener('click', function (e) {
        e.stopPropagation();
        dx = 0; dy = 0; applyTransform();
      });
    });
  }

  function initPanel() {
    var right = $('rightPanel');
    var left = $('leftPanel');
    var toggle = $('panelToggle');
    var handle = $('panelHandle');
    function collapsed() { return (right && right.classList.contains('collapsed')) || (left && left.classList.contains('collapsed')); }
    function setCollapsed(c) {
      if (right) right.classList.toggle('collapsed', c);
      if (left) left.classList.toggle('collapsed', c);
      document.body.classList.toggle('panels-hidden', c);
    }
    if (toggle) toggle.addEventListener('click', function () { setCollapsed(!collapsed()); });
    if (handle) handle.addEventListener('click', function () { setCollapsed(false); });
  }

  function boot() {
    // 嵌入工作台 iframe 时隐藏本页顶栏，标题行由工作台统一提供
    try { if (window.self !== window.top) document.body.classList.add('embedded'); } catch (e) {}
    initDock();
    initPanel();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
