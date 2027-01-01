// Sage landing page — scroll reveal, slideshow controls, demo video fallback
/* global document, fetch, IntersectionObserver, requestAnimationFrame, setTimeout, clearTimeout */
// Scroll reveal
const observerOptions = {
  threshold: 0.1,
  rootMargin: '0px 0px -50px 0px',
};

const observer = new IntersectionObserver((entries) => {
  entries.forEach((entry) => {
    if (entry.isIntersecting) {
      entry.target.style.opacity = '1';
      entry.target.style.transform = 'translateY(0)';
    }
  });
}, observerOptions);

document
  .querySelectorAll('.feature-card, .arch-layer, .principle, .slide-copy, .slide-visual')
  .forEach((el) => {
    el.style.opacity = '0';
    el.style.transform = 'translateY(20px)';
    el.style.transition = 'opacity 0.5s ease, transform 0.5s ease';
    observer.observe(el);
  });

// Slideshow controls
const slidesContainer = document.getElementById('slides');
const slideTabs = document.querySelectorAll('.slide-tab');
const slideDots = document.querySelectorAll('.slide-dot');
const prevBtn = document.getElementById('slidePrev');
const nextBtn = document.getElementById('slideNext');
const totalSlides = 5;
let currentSlide = 0;

function goToSlide(idx) {
  const targetIdx = Math.max(0, Math.min(totalSlides - 1, idx));
  currentSlide = targetIdx;
  slidesContainer.scrollTo({ left: targetIdx * slidesContainer.clientWidth, behavior: 'smooth' });
  updateSlideState();
}

function updateSlideState() {
  slideTabs.forEach((tab, i) => {
    const isActive = i === currentSlide;
    tab.classList.toggle('active', isActive);
    tab.setAttribute('aria-selected', isActive);
  });
  slideDots.forEach((dot, i) => dot.classList.toggle('active', i === currentSlide));
  prevBtn.disabled = currentSlide === 0;
  nextBtn.disabled = currentSlide === totalSlides - 1;

  // Re-trigger observer for the new slide's elements
  const activeSlide = slidesContainer.querySelectorAll('.slide')[currentSlide];
  if (activeSlide) {
    activeSlide.querySelectorAll('.slide-copy, .slide-visual').forEach((el) => {
      el.style.opacity = '0';
      el.style.transform = 'translateY(20px)';
      requestAnimationFrame(() => observer.observe(el));
    });
  }
}

slideTabs.forEach((tab) => {
  tab.addEventListener('click', () => goToSlide(parseInt(tab.dataset.slide)));
});

slideDots.forEach((dot) => {
  dot.addEventListener('click', () => goToSlide(parseInt(dot.dataset.slide)));
});

prevBtn.addEventListener('click', () => goToSlide(currentSlide - 1));
nextBtn.addEventListener('click', () => goToSlide(currentSlide + 1));

// Sync on manual scroll (touch swipe / scrollbar)
let scrollSyncTimer;
slidesContainer.addEventListener('scroll', () => {
  clearTimeout(scrollSyncTimer);
  scrollSyncTimer = setTimeout(() => {
    const idx = Math.round(slidesContainer.scrollLeft / slidesContainer.clientWidth);
    if (idx !== currentSlide && idx >= 0 && idx < totalSlides) {
      currentSlide = idx;
      updateSlideState();
    }
  }, 80);
});

// Keyboard navigation (arrow keys when slideshow is in view)
document.addEventListener('keydown', (e) => {
  if (e.key === 'ArrowLeft') {
    e.preventDefault();
    goToSlide(currentSlide - 1);
  } else if (e.key === 'ArrowRight') {
    e.preventDefault();
    goToSlide(currentSlide + 1);
  }
});

// Demo video: play when a source is present, otherwise surface a hint
const frame = document.getElementById('demoVideo');
const demoVideo = frame.querySelector('video');
const toast = document.getElementById('videoToast');
const VIDEO_FILE = 'assets/sage-demo.mp4';
let toastTimer;
let hintTimer;

function showVideoToast(fileName) {
  toast.innerHTML = '演示视频尚未就绪 — 将 <code>' + fileName + '</code> 放入项目后即可播放';
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 4000);
}

frame.addEventListener('click', (event) => {
  if (frame.classList.contains('playing')) return;
  if (!event.target.closest('.video-cover')) return;
  // Prevent click from triggering slide navigation
  event.stopPropagation();
  const attempt = demoVideo.play();
  if (attempt && typeof attempt.catch === 'function') {
    attempt.catch(() => showVideoToast(VIDEO_FILE));
  }
  // play() 的 promise 在源缺失时可能长时间不 settle，加一层状态兜底
  clearTimeout(hintTimer);
  hintTimer = setTimeout(() => {
    if (!frame.classList.contains('playing')) showVideoToast(VIDEO_FILE);
  }, 1200);
});

demoVideo.addEventListener('playing', () => {
  clearTimeout(hintTimer);
  frame.classList.add('playing');
});

// Runtime download config: site-config.json overrides embedded GitHub direct links
// (intranet deployments can point downloads at an internal mirror by editing that file)
fetch('site-config.json')
  .then((res) => (res.ok ? res.json() : Promise.reject(new Error('site-config unavailable'))))
  .then((config) => {
    const downloads = config && config.downloads;
    if (!downloads) return;
    document.querySelectorAll('[data-download]').forEach((link) => {
      const target = downloads[link.dataset.download];
      if (typeof target === 'string' && target.trim() !== '') {
        link.setAttribute('href', target);
      }
    });
  })
  .catch(() => {
    // keep embedded defaults
  });
