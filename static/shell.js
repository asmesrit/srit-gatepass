// Header behaviour shared by the three dashboards: tabs, user menu, phone menu.

// Shows one tab. Each dashboard's own showTab() calls this first.
function activateTab(id) {
    document.querySelectorAll('.tab-content').forEach(d => d.classList.toggle('active', d.id === id));
    document.querySelectorAll('.tab-btn').forEach(b => {
        const active = b.dataset.tab === id;
        b.classList.toggle('active', active);
        if (active) b.setAttribute('aria-current', 'page');
        else b.removeAttribute('aria-current');
    });
    setDrawerOpen(false);
    window.scrollTo(0, 0);
    // Keeps the tab when the page reloads after a change.
    history.replaceState(null, '', '#' + id);
}

// Opens the tab named in the address, if this dashboard has it.
document.addEventListener('DOMContentLoaded', () => {
    const id = location.hash.slice(1);
    const tab = id && document.querySelector(`.tab-btn[data-tab="${CSS.escape(id)}"]`);
    if (tab && !tab.classList.contains('active')) showTab(id);
});

function setDrawerOpen(open) {
    const drawer = document.getElementById('drawer');
    const wasOpen = !drawer.hidden;
    drawer.hidden = !open;
    document.body.style.overflow = open ? 'hidden' : '';
    if (open) document.querySelector('.drawer-close').focus();
    else if (wasOpen) document.querySelector('.menu-button').focus();
}

function setUserMenuOpen(open) {
    document.getElementById('user-dropdown').hidden = !open;
    document.querySelector('.user-button').setAttribute('aria-expanded', String(open));
}

document.querySelector('.menu-button').addEventListener('click', () => setDrawerOpen(true));
document.querySelector('.drawer-close').addEventListener('click', () => setDrawerOpen(false));
document.querySelector('.drawer-shade').addEventListener('click', () => setDrawerOpen(false));
document.querySelector('.user-button').addEventListener('click', () => {
    setUserMenuOpen(document.getElementById('user-dropdown').hidden);
});
document.addEventListener('mousedown', event => {
    if (!document.getElementById('user-menu').contains(event.target)) setUserMenuOpen(false);
});
document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    setUserMenuOpen(false);
    setDrawerOpen(false);
});
