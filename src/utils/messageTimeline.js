import { ref, computed, watch, nextTick, onUnmounted } from 'vue'

export function createMessageBuffer(keyOf, capacity = 120) {
  const items = new Map();
  let received = 0;

  function clear() {
    items.clear();
    received = 0;
  }

  return {
    get count() { return received; },
    add(item) {
      const key = keyOf(item);
      if (items.has(key)) return;
      if (items.size === capacity) items.delete(items.keys().next().value);
      items.set(key, item);
      received++;
    },
    find(predicate) {
      for (const item of items.values()) if (predicate(item)) return item;
    },
    take() {
      const batch = { items: [...items.values()], overflow: received > items.size };
      clear();
      return batch;
    },
    clear
  };
}

// Rows can change height after media loads or raw data is expanded.
export function useTimelineWindow(items, container, keyOf, isFollowing) {
  const heights = new Map();
  const measured = ref(0);
  const scrollTop = ref(0);
  const viewport = ref(600);
  const origin = ref(0);
  const estimate = 84;
  const overscan = 420;
  let observed = new Set();
  let disposed = false;
  let pinned = null;
  let pinnedScroll = 0;

  const layout = computed(() => {
    measured.value;
    const offsets = [0];
    const positions = new Map();
    for (const row of items.value) {
      const key = keyOf(row);
      positions.set(key, offsets.length - 1);
      offsets.push(offsets[offsets.length - 1] + (heights.get(key) || estimate));
    }
    return { offsets, positions };
  });

  function rowAt(y) {
    const offsets = layout.value.offsets;
    let lo = 0;
    let hi = offsets.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (offsets[mid + 1] <= y) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  const window = computed(() => {
    const offsets = layout.value.offsets;
    // 跟随最新消息时直接渲染末尾，避免首屏测高后把视口留在列表中间。
    const top = isFollowing()
      ? Math.max(0, offsets[offsets.length - 1] - viewport.value)
      : scrollTop.value - origin.value;
    const first = rowAt(top - overscan);
    const end = Math.min(items.value.length, rowAt(top + viewport.value + overscan) + 1);
    return {
      first, rows: items.value.slice(first, end),
      before: offsets[first], after: offsets[offsets.length - 1] - offsets[end]
    };
  });

  function readViewport() {
    const el = container.value;
    if (!el) return;
    if (isFollowing() || Math.abs(el.scrollTop - pinnedScroll) > 1) pinned = null;
    scrollTop.value = el.scrollTop;
    viewport.value = el.clientHeight;
    const spacer = el.querySelector("[data-timeline-start]");
    if (spacer) origin.value = spacer.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop - el.clientTop;
  }

  function renderedRow(el, key) {
    return [...el.querySelectorAll("[data-timeline-key]")].find(node => node.dataset.timelineKey === key);
  }

  function anchor(keepMessage = false) {
    const el = container.value;
    if (!el || !items.value.length) return null;
    const top = el.scrollTop - origin.value;
    const i = Math.min(rowAt(top), items.value.length - 1);
    const mark = { key: keyOf(items.value[i]), within: top - layout.value.offsets[i] };
    if (keepMessage) {
      // 同一天的旧消息插入后，原首行的日期分隔条会移走。记住消息本身的位置。
      const message = renderedRow(el, mark.key)?.lastElementChild;
      if (message) mark.messageTop = message.getBoundingClientRect().top - el.getBoundingClientRect().top;
    }
    return mark;
  }

  function restore(mark, pin = false) {
    const el = container.value;
    const i = mark && layout.value.positions.get(mark.key);
    if (!el || i == null) return;
    readViewport();
    const row = renderedRow(el, mark.key);
    if (row?.lastElementChild && mark.messageTop != null) {
      el.scrollTop += row.lastElementChild.getBoundingClientRect().top - el.getBoundingClientRect().top - mark.messageTop;
    } else if (row) {
      el.scrollTop += row.getBoundingClientRect().top - el.getBoundingClientRect().top - el.clientTop + mark.within;
    } else {
      el.scrollTop = origin.value + layout.value.offsets[i] + mark.within;
    }
    if (pin) pinned = mark;
    pinnedScroll = el.scrollTop;
    readViewport();
  }

  const resize = new ResizeObserver(entries => {
    if (disposed) return;
    const mark = isFollowing() ? null : pinned || anchor();
    let changed = false;
    for (const { target } of entries) {
      const key = target.dataset.timelineKey;
      if (!key || !target.isConnected) continue;
      const height = target.getBoundingClientRect().height;
      if (height && heights.get(key) !== height) {
        heights.set(key, height);
        changed = true;
      }
    }
    if (changed) {
      measured.value++;
      if (mark) {
        const previousTop = container.value?.scrollTop;
        nextTick(() => {
          if (!disposed && !isFollowing() && container.value?.scrollTop === previousTop) restore(mark);
        });
      }
    }
    readViewport();
  });

  function sync() {
    if (disposed) return;
    const el = container.value;
    const nodes = new Set(el ? [el, ...el.querySelectorAll("[data-timeline-key]")] : []);
    for (const old of observed) if (!nodes.has(old)) resize.unobserve(old);
    for (const node of nodes) if (!observed.has(node)) resize.observe(node);
    observed = nodes;
    readViewport();
  }

  watch([window, container], () => nextTick(sync), { flush: "post" });
  watch(items, () => {
    const current = layout.value.positions;
    for (const key of heights.keys()) if (!current.has(key)) heights.delete(key);
  });
  onUnmounted(() => {
    disposed = true;
    resize.disconnect();
    observed.clear();
    heights.clear();
  });
  return { window, readViewport, anchor, restore };
}
