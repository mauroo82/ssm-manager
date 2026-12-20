// Main application module
//app.js

/**
 * Per-session API token, rendered by the backend into
 * <meta name="ssm-api-token"> (see security.py). The backend rejects any
 * /api/* request that does not carry it, so other web pages and local
 * processes cannot drive the API.
 * @type {string}
 */
const SSM_API_TOKEN =
    document.querySelector('meta[name="ssm-api-token"]')?.content || '';

/**
 * Wraps window.fetch once so that every same-origin API call (URL string
 * starting with "/api/") automatically sends the X-SSM-Token header.
 * Doing it centrally means no individual fetch call can forget the token,
 * including the inline script in index.html (loaded after this file).
 * Non-API URLs and Request objects are passed through untouched.
 */
(() => {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = (input, init = {}) => {
        if (typeof input === 'string' && input.startsWith('/api/')) {
            // Merge with any caller-supplied headers (e.g. Content-Type).
            const headers = new Headers(init.headers || {});
            headers.set('X-SSM-Token', SSM_API_TOKEN);
            init = { ...init, headers };
        }
        return nativeFetch(input, init);
    };
})();

/**
 * Escapes a value for safe insertion into HTML, either as element text or
 * inside a double/single-quoted attribute value.
 *
 * Must be applied to EVERY dynamic value placed in an innerHTML template:
 * instance names, tags and other AWS data can be set by anyone with EC2
 * permissions in the account, and markup injected into this window could
 * call the local API.
 * @param {*} value - Any value (null/undefined become an empty string).
 * @returns {string} HTML-safe text.
 */
function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/**
 * Encodes a value as a JavaScript string literal for use as an argument in an
 * inline event handler, e.g. onclick="app.startSSH(${jsArg(id)})".
 *
 * escapeHtml() alone is NOT enough there: the browser decodes HTML entities
 * in the attribute before running the JavaScript, so an encoded quote would
 * become a real quote again. JSON.stringify produces a correctly escaped JS
 * string literal first; escapeHtml then makes it safe inside the attribute.
 * @param {*} value - The argument value (converted to string).
 * @returns {string} Attribute-safe JS string literal, including its quotes.
 */
function jsArg(value) {
    return escapeHtml(JSON.stringify(String(value ?? '')));
}

const app = {
    // State
    isConnected: false,
    refreshInterval: null,  // 
    refreshCountdown: 30,
    currentProfile: '',
    currentRegion: '',
    instances: [],
    connections: [],
    instanceFilter: null,
    instanceSearch: '',
    currentPage: 1,
    expandedInstances: new Set(),
    // File transfer state
    currentTransferInstanceId: null,
    currentTransferInstanceName: null,
    transferDirection: 'upload',
    activeTransferId: null,
    transferPollTimer: null,
    awsAccountId: null,  // Add AWS account ID state 
    // Cached DOM elements
    elements: {},
    
    // Bootstrap components
    modals: {},
    toasts: {},

    preferences: {
        startPort: 60000,
        endPort: 60100,
        logLevel: 'INFO'
    },
    // Initialize application
    async init() {
        console.log('Initializing application...');
        try {
            this.cacheElements();
            this.initializeComponents();
            this.setupEventListeners();
            // Started before anything that could fail on a fresh PC (e.g. no
            // AWS profiles yet), so the missing-software banner always shows.
            this.checkDependencies(); // Non-blocking AWS CLI / SSM plugin check
            await this.loadProfilesAndRegions();
            this.startConnectionMonitoring();
            this.checkForUpdate();   // Non-blocking update check in background
            console.log('Application initialized successfully');
        } catch (error) {
            console.error('Error initializing application:', error);
        }
    },

    // Cache DOM elements for better performance
    cacheElements() {
        console.log('Caching DOM elements...');
        this.elements = {
            profileSelect:    document.getElementById('profileSelect'),
            regionSelect:     document.getElementById('regionSelect'),
            connectBtn:       document.getElementById('connectBtn'),
            refreshBtn:       document.getElementById('refreshBtn'),
            autoRefreshSwitch:document.getElementById('autoRefreshSwitch'),
            refreshTimer:     document.getElementById('refreshTimer'),
            instancesList:    document.getElementById('instancesList'),
            instanceCount:    document.getElementById('instanceCount'),
            loadingOverlay:   document.getElementById('loadingOverlay')
        };
    },


    initializeComponents() {
        // Initialize modals
        console.log('Initializing Bootstrap components...');
        if (typeof bootstrap === 'undefined') {
            throw new Error('Bootstrap is not loaded. Please check your dependencies.');
        }
    
        // Check for required modal elements
        const instanceDetailsModal = document.getElementById('instanceDetailsModal');
        const customPortModal = document.getElementById('customPortModal');
        const preferencesModal = document.getElementById('preferencesModal');
    
        // Initialize instance details modal
        if (instanceDetailsModal) {
            this.modals.instanceDetails = new bootstrap.Modal(instanceDetailsModal);
        } else {
            console.warn('Instance details modal element not found');
        }
    
        // Initialize custom port modal
        if (customPortModal) {
            this.modals.customPort = new bootstrap.Modal(customPortModal);
        } else {
            console.warn('Custom port modal element not found');
        }
        // Add this in the initializeComponents function after the startPortForwardingBtn setup
        const modeSelect = document.getElementById('modeSelect');
        if (modeSelect) {
            modeSelect.onchange = () => this.handleModeChange();
        } else {
            console.warn('Mode select element not found');
        }
        
        // Initialize preferences modal
        if (preferencesModal) {
            this.modals.preferences = new bootstrap.Modal(preferencesModal);
        } else {
            console.warn('Preferences modal element not found');
        }
        
        // Setup preferences button
        const preferencesBtn = document.getElementById('preferencesBtn');
        if (preferencesBtn) {
            preferencesBtn.onclick = () => this.showPreferences();
        } else {
            console.warn('Preferences button not found');
        }

        const aboutModal = document.getElementById('aboutModal');
        if (aboutModal) {
            this.modals.about = new bootstrap.Modal(aboutModal);
        } else {
            console.warn('About modal element not found');
        }

        const fileTransferModal = document.getElementById('fileTransferModal');
        if (fileTransferModal) {
            this.modals.fileTransfer = new bootstrap.Modal(fileTransferModal);
            // Reset state when modal is closed so a new transfer starts clean
            fileTransferModal.addEventListener('hidden.bs.modal', () => {
                this.cancelTransfer();
                this.resetTransferModal();
            });
        } else {
            console.warn('File transfer modal element not found');
        }

        // Setup about button
        const aboutBtn = document.getElementById('aboutBtn');
        if (aboutBtn) {
            aboutBtn.onclick = () => this.showAbout();
        } else {
            console.warn('About button not found');
        }


        // Initialize tooltips
        const tooltips = document.querySelectorAll('[data-bs-toggle="tooltip"]');
        tooltips.forEach(tooltip => {
            try {
                new bootstrap.Tooltip(tooltip);
            } catch (error) {
                console.warn('Failed to initialize tooltip:', error);
            }
        });
    
        // Setup port forwarding button
        const startPortForwardingBtn = document.getElementById('startPortForwardingBtn');
        if (startPortForwardingBtn) {
            startPortForwardingBtn.onclick = () => this.startCustomPortForwarding();
        }
    
        // Setup preferences menu items
        const preferencesMenuItem = document.getElementById('preferencesMenuItem');
        if (preferencesMenuItem) {
            preferencesMenuItem.onclick = () => this.showPreferences();
        } else {
            console.warn('Preferences menu item not found');
        }
    
        // Setup preferences save button
        const savePreferencesBtn = document.getElementById('savePreferencesBtn');
        if (savePreferencesBtn) {
            savePreferencesBtn.onclick = () => this.savePreferences();
        } else {
            console.warn('Save preferences button not found');
        }
    
        // Load saved preferences
        this.loadPreferences();
    },

    showCustomPortModal(instanceId) {
        console.log(`Showing custom port modal for instance ${instanceId}`);
        
        // Store the instance ID
        this.selectedInstanceId = instanceId;
        
        // Safely get and reset the form
        const remotePortInput = document.getElementById('remotePort');
        if (remotePortInput) {
            remotePortInput.value = '80';
        }
        
        // Check if modal exists before showing
        if (this.modals.customPort) {
            this.modals.customPort.show();
        } else {
            console.error('Custom port modal not initialized');
            this.showError('Failed to show modal. Please check the console for details.');
        }
    },

    // Setup event listeners
    setupEventListeners() {
        console.log('Setting up event listeners...');
        this.elements.connectBtn.onclick = () => this.toggleConnection();
        this.elements.refreshBtn.onclick = () => this.refreshData();
        this.elements.autoRefreshSwitch.onchange = (e) => this.toggleAutoRefresh(e);
    },

    // Load profiles, regions and restore last used selections from preferences.json
    async loadProfilesAndRegions() {
        console.log('[Profile Loading] Starting to load profiles and regions...');
        try {
            // Fetch profiles, regions and saved preferences in parallel
            const [profilesRes, regionsRes, prefsRes] = await Promise.all([
                fetch('/api/profiles'),
                fetch('/api/regions'),
                fetch('/api/preferences')
            ]);

            if (!profilesRes.ok) throw new Error(`Failed to load profiles: ${profilesRes.status}`);
            if (!regionsRes.ok) throw new Error(`Failed to load regions: ${regionsRes.status}`);

            const profiles = await profilesRes.json();
            const regions = await regionsRes.json();
            const prefs = prefsRes.ok ? await prefsRes.json() : {};

            if (Array.isArray(profiles)) {
                this.updateSelect(this.elements.profileSelect, profiles);
                // Restore last profile only if it still exists in the list
                const saved = prefs.last_profile || '';
                if (saved && profiles.includes(saved)) {
                    this.elements.profileSelect.value = saved;
                }
            }

            if (Array.isArray(regions)) {
                this.updateSelect(this.elements.regionSelect, regions);
                // Restore last region only if it still exists in the list
                const saved = prefs.last_region || '';
                if (saved && regions.includes(saved)) {
                    this.elements.regionSelect.value = saved;
                }
            }
        } catch (error) {
            console.error('[Profile Loading] Error loading profiles and regions:', error);
            this.showError('Failed to load profiles and regions: ' + error.message);
        }
    },

    /**
     * Populates a select element with options, then restores the last saved value
     * from localStorage if it still exists in the new list.
     * Falls back to the placeholder option if the saved value is no longer valid.
     * @param {HTMLSelectElement} select - The select element to populate.
     * @param {string[]} options - The list of option values.
     */
    updateSelect(select, options) {
        if (!select || !options) return;
        console.log(`Updating select ${select.id} with options:`, options);

        // Build placeholder: "Select Profile" / "Select Region"
        const label = select.id.replace('Select', '');
        select.innerHTML = `<option value="">Select ${label}</option>`;
        options.forEach(option => {
            const opt = document.createElement('option');
            opt.value = option;
            opt.textContent = option;
            select.appendChild(opt);
        });
    },

    // Toggle connection state
    async toggleConnection() {
        if (this.isConnected) {
            if (!confirm('Are you sure you want to disconnect?')) return;
            this.disconnect();
            return;
        }

        const profile = this.elements.profileSelect.value;
        const region = this.elements.regionSelect.value;

        if (!profile || !region) {
            this.showError('Please select both profile and region');
            return;
        }

        try {
            this.showLoading();
            const response = await fetch('/api/connect', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ profile, region })
            });

            if (!response.ok) throw new Error('Connection failed');
            
            // Get the response data
            const result = await response.json();  
            if (result.status === 'success') {
                this.isConnected = true;
                this.currentProfile = profile;
                this.currentRegion = region;
                this.awsAccountId = result.account_id;  // Store account ID
                // Update UI with account ID and console link
                this.updateAwsAccountDisplay();

                this.elements.connectBtn.innerHTML = '<i class="bi bi-plug fs-5"></i> Disconnect';
                this.elements.connectBtn.classList.replace('btn-success', 'btn-danger');

                // Lock dropdowns — profile/region cannot change while connected
                this.elements.profileSelect.disabled = true;
                this.elements.regionSelect.disabled = true;
                document.getElementById('refreshProfilesBtn').disabled = true;

                // Persist last used profile/region to preferences.json for restore on next app open
                fetch('/api/preferences', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ last_profile: profile, last_region: region })
                }).catch(err => console.error('Failed to save profile/region to preferences:', err));
            
                await this.loadInstances();
                this.showSuccess('Connected successfully');
            } else {
                throw new Error(result.error || 'Connection failed');
            }
        } catch (error) {
            this.showError('Connection error: ' + error.message);
        } finally {
            this.hideLoading();
        }
    },

    // function to update AWS account display
    updateAwsAccountDisplay() {
        const accountContainer = document.getElementById('accountIdContainer');
        const accountId = document.getElementById('awsAccountId');
        
        if (this.isConnected && this.awsAccountId) {
            // Show account ID
            accountId.textContent = this.awsAccountId;
            // Show the container
            accountContainer.style.display = 'block';
        } else {
            // Hide when disconnected
            accountContainer.style.display = 'none';
            accountId.textContent = '';
        }
    },


    // Disconnect from AWS
    disconnect() {
        this.isConnected = false;
        this.currentProfile = '';
        this.currentRegion = '';
        this.awsAccountId = null; // Clear account ID
        this.instances = [];
        this.connections = [];
        
        this.updateAwsAccountDisplay();
        this.elements.connectBtn.innerHTML = '<i class="bi bi-plug"></i> Connect';
        this.elements.connectBtn.classList.replace('btn-danger', 'btn-success');

        // Unlock dropdowns on disconnect
        this.elements.profileSelect.disabled = false;
        this.elements.regionSelect.disabled = false;
        document.getElementById('refreshProfilesBtn').disabled = false;

        this.elements.instancesList.innerHTML = '';
        this.elements.connectionsList.innerHTML = '';
        this.updateCounters();
        
        if (this.autoRefreshInterval) {
            this.toggleAutoRefresh({ target: { checked: false }});
        }
        
        this.showSuccess('Disconnected successfully');
    },



    
    
    // Load instances
    async loadInstances() {
        if (!this.isConnected) return;
        
        try {
            const response = await fetch('/api/instances');
            if (!response.ok) throw new Error('Failed to load instances');
            
            this.instances = await response.json();
            this.renderInstances();
            this.updateCounters();
        } catch (error) {
            this.showError('Failed to load instances: ' + error.message);
        }
    },

    // Render instances list applying type filter, search filter and pagination
    renderInstances() {
        this.elements.instancesList.innerHTML = '';

        // 1. Type filter
        const f = this.instanceFilter;
        let filtered = this.instances.filter(i => {
            if (!f || f === 'all') return true;
            const os = (i.os || '').toLowerCase();
            if (f === 'linux')   return os.includes('linux') || os.includes('unix');
            if (f === 'windows') return os.includes('windows');
            if (f === 'ssm')     return i.has_ssm;
            if (f === 'active')  return this.connections.some(c => c.instanceId === i.id);
            return true;
        });

        // 2. Search filter (instance ID or name)
        if (this.instanceSearch) {
            filtered = filtered.filter(i =>
                i.id.toLowerCase().includes(this.instanceSearch) ||
                (i.name || '').toLowerCase().includes(this.instanceSearch)
            );
        }

        // 3. Pagination
        const PAGE_SIZE = 20;
        const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
        if (this.currentPage > totalPages) this.currentPage = totalPages;
        const start = (this.currentPage - 1) * PAGE_SIZE;
        const paged  = filtered.slice(start, start + PAGE_SIZE);

        paged.forEach(instance => {
            const card = this.createInstanceCard(instance);
            this.elements.instancesList.appendChild(card);
        });

        // Restore expanded cards
        this.expandedInstances.forEach(id => {
            const body = document.getElementById(`iexpand-${id}`);
            const chev = document.getElementById(`ichev-${id}`);
            if (body) body.style.display = 'block';
            if (chev) chev.className = 'bi bi-chevron-down instance-chevron';
        });
        this.renderConnections();
        this.renderPagination(filtered.length, totalPages);
    },

    // Render pagination controls; hidden when total <= 20
    renderPagination(total, totalPages) {
        const container = document.getElementById('instancesPagination');
        if (!container) return;
        if (total <= 20) { container.innerHTML = ''; return; }

        const cur = this.currentPage;
        // Show up to 5 page buttons centred around current page
        let ps = Math.max(1, cur - 2);
        let pe = Math.min(totalPages, ps + 4);
        if (pe - ps < 4) ps = Math.max(1, pe - 4);
        const pages = Array.from({ length: pe - ps + 1 }, (_, i) => ps + i);

        const from = (cur - 1) * 20 + 1;
        const to   = Math.min(cur * 20, total);

        container.innerHTML = `
            <nav class="d-flex justify-content-between align-items-center mt-2 pt-2 border-top px-1">
                <small class="text-muted">${from}–${to} of ${total} instances</small>
                <ul class="pagination pagination-sm mb-0">
                    <li class="page-item ${cur === 1 ? 'disabled' : ''}">
                        <button class="page-link" onclick="app.setPage(${cur - 1})">&#8249;</button>
                    </li>
                    ${pages.map(p => `
                        <li class="page-item ${p === cur ? 'active' : ''}">
                            <button class="page-link" onclick="app.setPage(${p})">${p}</button>
                        </li>`).join('')}
                    <li class="page-item ${cur === totalPages ? 'disabled' : ''}">
                        <button class="page-link" onclick="app.setPage(${cur + 1})">&#8250;</button>
                    </li>
                </ul>
            </nav>`;
    },

    setPage(page) {
        this.currentPage = page;
        this.renderInstances();
    },

    onSearchInput(value) {
        this.instanceSearch = value.trim().toLowerCase();
        this.currentPage = 1;
        const clearBtn = document.getElementById('instanceSearchClear');
        if (clearBtn) clearBtn.style.display = this.instanceSearch ? '' : 'none';
        this.renderInstances();
    },

    clearSearch() {
        this.instanceSearch = '';
        this.currentPage = 1;
        const input = document.getElementById('instanceSearchInput');
        if (input) input.value = '';
        const clearBtn = document.getElementById('instanceSearchClear');
        if (clearBtn) clearBtn.style.display = 'none';
        this.renderInstances();
    },

    // Toggle instance filter; clicking the active filter resets it
    setFilter(type) {
        this.instanceFilter = (this.instanceFilter === type || type === 'all') ? null : type;
        this.currentPage = 1;
        const map = { linux: 'countLinuxBadge', windows: 'countWindowsBadge', ssm: 'countSsmBadge', active: 'countActiveBadge', all: 'instanceCount' };
        Object.entries(map).forEach(([key, id]) => {
            const el = document.getElementById(id);
            if (el) el.classList.toggle('ssm-counter-active', this.instanceFilter === key);
        });
        this.renderInstances();
    },

    // Create compact instance card with expandable detail section
    createInstanceCard(instance) {
        const card = document.createElement('div');
        card.id = `icard-${instance.id}`;

        const os = (instance.os || '').toLowerCase();
        const osClass = os.includes('windows') ? 'os-windows'
                      : (os.includes('linux') || os.includes('unix')) ? 'os-linux'
                      : '';
        const statusClass = instance.state === 'running' ? 'success' : 'danger';
        const ssmBadge = instance.has_ssm
            ? '<span class="badge badge-fucsia status-badge">SSM</span>'
            : '<span class="badge bg-secondary status-badge">No SSM</span>';

        // Every AWS-provided value is escaped: the Name tag in particular is
        // free text that anyone with ec2:CreateTags can set (stored XSS).
        // Values passed to inline handlers go through jsArg() (see its doc).
        const id    = escapeHtml(instance.id);
        const idArg = jsArg(instance.id);

        card.innerHTML = `
            <div class="instance-card card ${osClass} ${instance.has_ssm ? '' : 'non-ssm'}">
                <div class="card-body py-2 px-3">
                    <!-- Compact row: always visible -->
                    <div class="d-flex align-items-center gap-2">
                        <button class="btn btn-link p-0 text-muted instance-chevron-btn"
                                onclick="app.toggleInstanceExpand(${idArg})"
                                data-bs-toggle="tooltip" title="Expand / Collapse">
                            <i class="bi bi-chevron-right instance-chevron" id="ichev-${id}"></i>
                        </button>
                        <span class="fw-semibold flex-grow-1">${escapeHtml(instance.name)}</span>
                        <!-- Connection indicator: populated by renderConnections -->
                        <span id="iconn-ind-${id}"></span>
                        <div class="d-flex gap-1">
                            ${instance.has_ssm ? `
                                <button class="btn btn-sm btn-dark" onclick="app.startSSH(${idArg})">
                                    <i class="bi bi-terminal"></i> SSH
                                </button>
                                ${!os.includes('linux') ? `
                                <button class="btn btn-sm btn-primary" onclick="app.startRDP(${idArg})">
                                    <i class="bi bi-display"></i> RDP
                                </button>` : ''}
                                <button class="btn btn-sm btn-purple text-white" onclick="app.showCustomPortModal(${idArg})">
                                    <i class="bi bi-arrow-left-right"></i> Port
                                </button>
                                ${!os.includes('windows') ? `
                                <button class="btn btn-sm btn-success text-white"
                                        data-instance-id="${id}"
                                        data-instance-name="${escapeHtml(instance.name)}"
                                        onclick="app.openFileTransfer(this.dataset.instanceId, this.dataset.instanceName)"
                                        data-bs-toggle="tooltip" title="File Transfer (SCP)">
                                    <i class="bi bi-files"></i> File
                                </button>` : ''}
                            ` : ''}
                            <button class="btn btn-sm btn-ottanio text-white" onclick="app.showInstanceDetails(${idArg})">
                                <i class="bi bi-info-circle"></i> Info
                            </button>
                        </div>
                    </div>
                    <!-- Expanded detail section: hidden by default -->
                    <div class="instance-expand-body" id="iexpand-${id}" style="display:none;">
                        <div class="mt-2 ps-4 border-top pt-2">
                            <small class="text-muted d-block mb-1">${id}</small>
                            <div class="d-flex flex-wrap gap-1 mb-2">
                                <span class="badge bg-${statusClass} status-badge">${escapeHtml(instance.state)}</span>
                                <span class="badge bg-warning status-badge">${escapeHtml(instance.type)}</span>
                                <span class="badge bg-info status-badge">${escapeHtml(instance.os)}</span>
                                ${ssmBadge}
                            </div>
                            <!-- Active connections for this instance, populated by renderConnections -->
                            <div id="iconns-${id}"></div>
                        </div>
                    </div>
                </div>
            </div>
        `;

        return card;
    },

    // Toggle expand/collapse of an instance card detail section
    toggleInstanceExpand(instanceId) {
        const body = document.getElementById(`iexpand-${instanceId}`);
        const chev = document.getElementById(`ichev-${instanceId}`);
        if (!body) return;
        const expanding = body.style.display === 'none';
        body.style.display = expanding ? 'block' : 'none';
        if (chev) chev.className = expanding
            ? 'bi bi-chevron-down instance-chevron'
            : 'bi bi-chevron-right instance-chevron';
        // Persist expanded state so refresh doesn't collapse cards
        if (expanding) this.expandedInstances.add(instanceId);
        else           this.expandedInstances.delete(instanceId);
    },

    // Utility functions
    showLoading() {
        if (this.elements.loadingOverlay) {
            this.elements.loadingOverlay.classList.remove('d-none');
        }
    },

    hideLoading() {
        if (this.elements.loadingOverlay) {
            this.elements.loadingOverlay.classList.add('d-none');
        }
    },

    /**
     * Check GitHub for a newer release and show a dismissible banner if one is found.
     * Runs in background — any network error is silently ignored.
     */
    async checkForUpdate() {
        try {
            const response = await fetch('/api/check-update');
            if (!response.ok) return;
            const data = await response.json();
            if (!data.update_available) return;

            const banner = document.createElement('div');
            banner.id = 'updateBanner';
            banner.className = 'alert alert-warning alert-dismissible d-flex align-items-center gap-2 mb-0 rounded-0 py-2';
            banner.setAttribute('role', 'alert');
            banner.innerHTML = `
                <i class="bi bi-arrow-up-circle-fill fs-5"></i>
                <span>
                    New version available: <strong>v${escapeHtml(data.latest_version)}</strong>
                    (current: v${escapeHtml(data.current_version)}).
                    <a href="${escapeHtml(data.release_url)}" target="_blank" class="alert-link ms-1">Download now</a>
                </span>
                <button type="button" class="btn-close ms-auto" data-bs-dismiss="alert" aria-label="Close"></button>
            `;
            // Insert at top of page, before main container
            document.body.insertBefore(banner, document.body.firstChild);
        } catch (err) {
            console.warn('Update check failed:', err);
        }
    },

    /**
     * Checks that the AWS CLI and the Session Manager Plugin are installed and,
     * if any is missing, shows a persistent red banner at the top of the page
     * with a link to the official AWS installation guide for each one.
     *
     * Profiles, Connect and the instance list work without these tools (they
     * use boto3), but every session (SSH, RDP, Port, File) needs both, so the
     * user must be told up front instead of seeing sessions silently fail.
     * Runs in background; a network/backend error simply shows no banner.
     */
    async checkDependencies() {
        try {
            const response = await fetch('/api/dependencies');
            if (!response.ok) return;
            const data = await response.json();
            if (data.all_ok) return;

            const missing = (data.tools || []).filter(t => !t.found);
            const items = missing.map(t => `
                <li>
                    <strong>${escapeHtml(t.name)}</strong> —
                    <a href="${escapeHtml(t.install_url)}" target="_blank" class="alert-link">
                        official AWS installation guide
                    </a>
                </li>`).join('');

            const banner = document.createElement('div');
            banner.id = 'dependencyBanner';
            banner.className = 'alert alert-danger mb-0 rounded-0 py-2';
            banner.setAttribute('role', 'alert');
            banner.innerHTML = `
                <div class="d-flex align-items-start gap-2">
                    <i class="bi bi-exclamation-triangle-fill fs-5"></i>
                    <div>
                        <strong>Missing required software.</strong>
                        SSH, RDP, port forwarding and file transfer will not work until you install:
                        <ul class="mb-1 mt-1">${items}</ul>
                        <small>After installing, <strong>close and reopen SSM Manager</strong>
                        so it can find the new tools.</small>
                    </div>
                </div>`;
            // Insert at the very top so it is visible above the header.
            document.body.insertBefore(banner, document.body.firstChild);
        } catch (err) {
            console.warn('Dependency check failed:', err);
        }
    },

    showError(message) {
        this.showToast(message, 'danger');
    },

    showSuccess(message) {
        this.showToast(message, 'success');
    },

    showToast(message, type = 'info') {
        const toastContainer = document.querySelector('.toast-container');
        const toast = document.createElement('div');
        toast.className = `toast align-items-center border-0 bg-${type} text-white`;
        toast.setAttribute('role', 'alert');
        toast.innerHTML = `
            <div class="d-flex">
                <div class="toast-body"></div>
                <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
            </div>
        `;
        // Messages often embed backend errors and instance names: always set
        // them as plain text, never as HTML.
        toast.querySelector('.toast-body').textContent = message;
        toastContainer.appendChild(toast);
        const bsToast = new bootstrap.Toast(toast);
        bsToast.show();
        toast.addEventListener('hidden.bs.toast', () => toast.remove());
    },

    debounce(func, wait) {
        let timeout;
        return function executedFunction(...args) {
            const later = () => {
                clearTimeout(timeout);
                func(...args);
            };
            clearTimeout(timeout);
            timeout = setTimeout(later, wait);
        };
    },

    /**
     * Updates all counters in the UI: total, Linux, Windows, SSM-enabled instances
     * and active connections. Reads from this.instances and this.connections arrays.
     */
    updateCounters() {
        const total = this.instances.length;
        const linux = this.instances.filter(i =>
            i.os && (i.os.toLowerCase().includes('linux') || i.os.toLowerCase().includes('unix'))
        ).length;
        const windows = this.instances.filter(i =>
            i.os && i.os.toLowerCase().includes('windows')
        ).length;
        const ssm = this.instances.filter(i => i.has_ssm).length;

        document.getElementById('countTotal').textContent = total;
        document.getElementById('countLinux').textContent = linux;
        document.getElementById('countWindows').textContent = windows;
        document.getElementById('countSsm').textContent = ssm;

        const activeEl = document.getElementById('countActive');
        if (activeEl) activeEl.textContent = this.connections.length;
    },

    // Connection Management Methods
    async startSSH(instanceId) {
        try {
            this.showLoading();
            const response = await fetch(`/api/ssh/${instanceId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    profile: this.currentProfile,
                    region: this.currentRegion
                })
            });
    
            // Show the backend reason (invalid input, missing AWS CLI/plugin...).
            if (!response.ok) {
                const errData = await response.json().catch(() => ({}));
                throw new Error(errData.error || 'Failed to start SSH session');
            }
            
            const result = await response.json();
            
            if (result.status === 'success') {
                this.addConnection({
                    id: result.connection_id,  // Usa il connection_id dal backend
                    instanceId: instanceId,
                    type: 'SSH',
                    timestamp: new Date(),
                    status: 'active'
                });
                this.showSuccess('SSH session started successfully');
            } else {
                throw new Error(result.error || 'Failed to start SSH session');
            }
        } catch (error) {
            this.showError('SSH connection error: ' + error.message);
        } finally {
            this.hideLoading();
        }
    },

    async startRDP(instanceId) {
        try {
            this.showLoading();
            const response = await fetch(`/api/rdp/${instanceId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    profile: this.currentProfile,
                    region: this.currentRegion
                })
            });
    
            // Show the backend reason (invalid input, missing AWS CLI/plugin...).
            if (!response.ok) {
                const errData = await response.json().catch(() => ({}));
                throw new Error(errData.error || 'Failed to start RDP session');
            }
            
            const result = await response.json();
            
            if (result.status === 'success') {
                this.addConnection({
                    id: result.connection_id,  // Cambiato da this.generateConnectionId()
                    instanceId: instanceId,
                    type: 'RDP',
                    localPort: result.local_port,  // Rinominato da port a local_port
                    remotePort: "3389",  // Aggiunto il remote port esplicito per RDP
                    timestamp: new Date(),
                    status: 'active'
                });
                this.showSuccess(`RDP session started on port ${result.local_port}`);
            } else {
                throw new Error(result.error || 'Failed to start RDP session');
            }
        } catch (error) {
            this.showError('RDP connection error: ' + error.message);
        } finally {
            this.hideLoading();
        }
    },

    showCustomPortModal(instanceId) {
        console.log(`Showing custom port modal for instance ${instanceId}`);
        // Store the instance ID for use when starting the connection
        this.selectedInstanceId = instanceId;
        
        // Reset the form
        document.getElementById('remotePort').value = '80';
        
        // Show the modal
        this.modals.customPort.show();
    },


    async showInstanceDetails(instanceId) {
        console.log(`Showing instance details for ${instanceId}`);
        
        try {
            this.showLoading();
            
            // Fetch instance details from backend
            const response = await fetch(`/api/instance-details/${instanceId}`);
            if (!response.ok) throw new Error('Failed to fetch instance details');
            
            const details = await response.json();
            if (!details) throw new Error('No instance details found');
            
            // Update modal content
            const contentDiv = document.getElementById('instanceDetailsContent');
            const isWindows = (details.platform || '').toLowerCase().includes('windows');

            contentDiv.innerHTML = `
                <div class="table-responsive">
                    <table class="table table-hover">
                        <tbody>
                            ${this.createDetailRow('Instance ID', details.id)}
                            ${this.createDetailRow('Name', details.name)}
                            ${this.createDetailRow('Platform', details.platform)}
                            ${this.createDetailRow('Last Started', details.last_started)}
                            ${this.createDetailRow('Created At', details.created_at)}
                            ${this.createDetailRow('Public IPv4', details.public_ip)}
                            ${this.createDetailRow('Private IPv4', details.private_ip)}
                            ${this.createDetailRow('VPC ID', details.vpc_id)}
                            ${this.createDetailRow('Subnet ID', details.subnet_id)}
                            ${this.createDetailRow('IAM Role', details.iam_role)}
                            ${this.createDetailRow('AMI ID', details.ami_id)}
                            ${this.createDetailRow('SSH Key', details.key_name)}
                            ${this.createDetailRow('Security Groups', details.security_groups)}
                        </tbody>
                    </table>
                    <div class="text-muted small text-center mt-2">
                        Click on any value to copy to clipboard
                    </div>
                </div>
                ${isWindows ? `
                <hr>
                <div id="winPasswordSection">
                    <h6 class="mb-2"><i class="bi bi-key-fill me-1"></i>Decrypt Administrator Password</h6>
                    <div class="mb-2">
                        <label class="form-label small mb-1">Paste your PEM private key:</label>
                        <textarea id="winPemKey" class="form-control form-control-sm font-monospace"
                                  rows="5" placeholder="-----BEGIN RSA PRIVATE KEY-----&#10;...&#10;-----END RSA PRIVATE KEY-----"></textarea>
                    </div>
                    <button class="btn btn-sm btn-warning" id="winDecryptBtn"
                            onclick="app.decryptWindowsPassword(${jsArg(details.id)})">
                        <i class="bi bi-unlock-fill me-1"></i>Decrypt Password
                    </button>
                    <div id="winPasswordResult" class="mt-2"></div>
                </div>` : ''}
            `;

            // Add click handlers for copying
            contentDiv.querySelectorAll('.copy-value').forEach(element => {
                element.addEventListener('click', () => this.copyToClipboard(element.dataset.value));
            });

            // Show the modal
            this.modals.instanceDetails.show();
            
        } catch (error) {
            console.error('Error showing instance details:', error);
            this.showError('Failed to load instance details');
        } finally {
            this.hideLoading();
        }
    },
    
    /**
     * Decrypt the Windows Administrator password for a Windows EC2 instance.
     * Reads the PEM key from the textarea, sends it to the backend which calls
     * EC2 get_password_data and decrypts locally with RSA PKCS1v15.
     * The private key is sent only to localhost — never to AWS.
     * @param {string} instanceId - EC2 instance ID.
     */
    async decryptWindowsPassword(instanceId) {
        const pemKey = (document.getElementById('winPemKey')?.value || '').trim();
        const resultDiv = document.getElementById('winPasswordResult');
        const btn = document.getElementById('winDecryptBtn');

        if (!pemKey) {
            resultDiv.innerHTML = '<div class="alert alert-warning py-1 mb-0 small">Paste your PEM private key first.</div>';
            return;
        }

        btn.disabled = true;
        btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Decrypting…';
        resultDiv.innerHTML = '';

        try {
            const response = await fetch(`/api/windows-password/${instanceId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ private_key: pemKey }),
            });
            const data = await response.json();

            if (!response.ok || data.error) {
                resultDiv.innerHTML = `<div class="alert alert-danger py-1 mb-0 small">${escapeHtml(data.error || 'Decryption failed')}</div>`;
            } else {
                // The password is free text (may contain quotes, < & etc.):
                // escape it for display and copy it via a listener instead of
                // embedding it in an inline onclick attribute.
                resultDiv.innerHTML = `
                    <div class="alert alert-success py-2 mb-0">
                        <div class="small text-muted mb-1">Administrator Password:</div>
                        <div class="d-flex align-items-center gap-2">
                            <code id="winPassword" class="fs-6 user-select-all">${escapeHtml(data.password)}</code>
                            <button class="btn btn-sm btn-outline-secondary py-0" id="winPasswordCopyBtn">
                                <i class="bi bi-clipboard"></i>
                            </button>
                        </div>
                    </div>`;
                const password = data.password;
                document.getElementById('winPasswordCopyBtn')
                    .addEventListener('click', () => this.copyToClipboard(password));
            }
        } catch (err) {
            resultDiv.innerHTML = `<div class="alert alert-danger py-1 mb-0 small">Request failed: ${escapeHtml(err.message)}</div>`;
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<i class="bi bi-unlock-fill me-1"></i>Decrypt Password';
        }
    },

    // Helper method to create detail rows
    createDetailRow(label, value) {
        // Values come from EC2 (name tag, security group names, key name...):
        // escape both the visible text and the data-value attribute.
        const safeValue = escapeHtml(value);
        return `
            <tr>
                <td class="fw-bold" style="width: 35%">${escapeHtml(label)}:</td>
                <td>
                    <span class="copy-value" role="button" data-value="${safeValue}"
                          style="cursor: pointer" title="Click to copy">
                        ${safeValue}
                    </span>
                </td>
            </tr>
        `;
    },
    
    // Helper method to copy to clipboard
    async copyToClipboard(text) {
        try {
            await navigator.clipboard.writeText(text);
            this.showSuccess('Copied to clipboard');
        } catch (error) {
            console.error('Failed to copy:', error);
            this.showError('Failed to copy to clipboard');
        }
    },




    async startCustomPortForwarding() {
        const remotePort = document.getElementById('remotePort').value;
        const instanceId = this.selectedInstanceId;
    
        if (!remotePort || !instanceId) {
            this.showError('Please specify a remote port');
            return;
        }
    
        try {
            this.showLoading();
            const response = await fetch(`/api/custom-port/${instanceId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    profile: this.currentProfile,
                    region: this.currentRegion,
                    remote_port: remotePort
                })
            });
    
            if (!response.ok) throw new Error('Failed to start port forwarding');
            
            const result = await response.json();
            
            if (result.status === 'success') {
                this.addConnection({
                    id: result.connection_id,  // Usa l'ID generato dal backend
                    instanceId: instanceId,
                    type: 'Custom Port',
                    localPort: result.local_port,
                    remotePort: result.remote_port,
                    timestamp: new Date(),
                    status: 'active'
                });
                this.showSuccess(`Port forwarding started (Local: ${result.local_port}, Remote: ${result.remote_port})`);
                this.modals.customPort.hide();
            } else {
                throw new Error(result.error || 'Failed to start port forwarding');
            }
        } catch (error) {
            this.showError('Port forwarding error: ' + error.message);
        } finally {
            this.hideLoading();
        }
    },

    // Connection Management
    addConnection(connection) {
        this.connections.push(connection);
        this.renderConnections();
        this.updateCounters();
    },

    async terminateConnection(connectionId) {
        try {
            this.showLoading();
            const response = await fetch(`/api/terminate-connection/${connectionId}`, {
                method: 'POST'
            });
    
            if (!response.ok) {
                const errorData = await response.json();
                throw new Error(errorData.error || 'Failed to terminate connection');
            }
            
            this.connections = this.connections.filter(c => c.id !== connectionId);
            this.renderConnections();
            this.updateCounters();
            this.showSuccess('Connection terminated successfully');
        } catch (error) {
            this.showError('Failed to terminate connection: ' + error.message);
        } finally {
            this.hideLoading();
        }
    },

    renderConnections() {
        const container = this.elements.connectionsList;
        container.innerHTML = '';

        if (this.connections.length === 0) {
            container.innerHTML = `
                <div class="text-center text-muted p-4">
                    <i class="bi bi-diagram-2 fs-2"></i>
                    <p class="mt-2">No active connections</p>
                </div>
            `;
            return;
        }

        this.connections.forEach(conn => {
            const element = document.createElement('div');
            element.className = 'connection-item';
            
            // Format timestamp
            const timestamp = new Date(conn.timestamp).toLocaleTimeString();
            
            // Create connection info based on type
            let connectionInfo = '';
            if (conn.type === 'RDP' || conn.type === 'Custom Port') {
                connectionInfo = `
                    <div class="text-muted small">
                        Local Port: ${escapeHtml(conn.localPort)}
                        ${conn.remotePort ? `, Remote Port: ${escapeHtml(conn.remotePort)}` : ''}
                    </div>
                `;
            }

            // NOTE: this object-literal renderConnections is overridden by
            // app.renderConnections further below; values are escaped anyway
            // so the method stays safe if it is ever used again.
            element.innerHTML = `
                <div class="d-flex justify-content-between align-items-start">
                    <div>
                        <div class="d-flex align-items-center gap-2">
                            <span class="badge 
                                ${this.getConnectionTypeColor(conn.type) === 'dark' ? 'bg-dark' : ''} 
                                ${this.getConnectionTypeColor(conn.type) === 'primary' ? 'bg-primary' : ''}" 
                                style="${this.getConnectionTypeColor(conn.type) === '#800080' ? `background-color: #800080;` : ''}">
                                ${escapeHtml(conn.type)}
                            </span>
                        </div>
                        <div class="text-muted small"><b>ID: ${escapeHtml(this.getInstanceName(conn.instanceId))}</b></div>
                        ${connectionInfo}
                        <div class="text-muted small">Started at ${timestamp}</div>
                    </div>
                    <button class="btn btn-sm btn-outline-danger"
                            onclick="app.terminateConnection(${jsArg(conn.id)})">
                        <i class="bi bi-x-lg"></i>
                    </button>
                </div>

            `;
            
            container.appendChild(element);
        });
    },

    // Utility methods for connections
    getConnectionTypeColor(type) {
        const colors = {
            'SSH': 'dark',
            'RDP': 'primary',
            'Custom Port': '#800080'
        };
        return colors[type] || 'secondary';
    },

    getInstanceName(instanceId) {
        const instance = this.instances.find(i => i.id === instanceId);
        return instance ? instance.name : instanceId;
    },

    generateConnectionId() {
        return 'conn_' + Math.random().toString(36).substring(2, 11);
    },

    // Connection monitoring
    startConnectionMonitoring() {
        setInterval(() => this.checkConnections(), 5000);
    },

    async checkConnections() {
        if (!this.isConnected || this.connections.length === 0) return;
    
        try {
            const response = await fetch('/api/active-connections');
            if (!response.ok) throw new Error('Failed to check connections');
            
            const activeConnections = await response.json();
            const activeIds = new Set(activeConnections.map(c => c.connection_id));
            
            // Rimuovi le connessioni che non sono più attive
            const previousCount = this.connections.length;
            this.connections = this.connections.filter(conn => {
                const isActive = activeIds.has(conn.id);
                if (!isActive) {
                    console.log(`Connection ${conn.id} is no longer active`);
                    this.showToast(`Connection to ${this.getInstanceName(conn.instanceId)} was terminated`, 'warning');
                }
                return isActive;
            });
    
            if (previousCount !== this.connections.length) {
                this.renderConnections();
                this.updateCounters();
            }
        } catch (error) {
            console.error('Error checking connections:', error);
        }
    },

    // Stubs declared here so the IDE type system recognises these properties;
    // the real implementations are assigned below via app.xxx = function() after the literal.
    showPreferences: async function() {},
    savePreferences: async function() {},
    loadPreferences: async function() {},

};

    



    app.refreshData = async function() {
        if (!this.isConnected) return;

        // Show inline spinner in the instances list only — do not cover the whole UI
        this.elements.instancesList.innerHTML = `
            <div class="d-flex justify-content-center align-items-center py-5">
                <div class="spinner-border text-primary" role="status">
                    <span class="visually-hidden">Loading...</span>
                </div>
            </div>`;

        try {
            const response = await fetch('/api/refresh', { method: 'POST' });
            if (!response.ok) throw new Error('Refresh failed');

            const result = await response.json();
            if (result.status === 'success') {
                this.instances = result.instances;
                this.renderInstances();
                this.updateCounters();
            }
        } catch (error) {
            this.showError('Failed to refresh data: ' + error.message);
            this.toggleAutoRefresh(false);
            this.renderInstances();  // Restore previous list on error
        }
    };
    
    app.toggleAutoRefresh = function(enabled) {
        if (enabled && enabled.target) {
            enabled = enabled.target.checked;
        }
        
        console.log('Toggle auto-refresh:', enabled);
        
        if (enabled) {
            this.startAutoRefresh();
        } else {
            this.stopAutoRefresh();
        }
    };
    
    app.startAutoRefresh = function() {
        console.log('Starting auto-refresh');
        this.refreshCountdown = 30;
        this.updateRefreshTimer();
    
        // Clear any existing interval
        if (this.refreshInterval) {
            clearInterval(this.refreshInterval);
        }
    
        // Set new interval for countdown and refresh
        this.refreshInterval = setInterval(() => {
            this.refreshCountdown--;
            this.updateRefreshTimer();
    
            if (this.refreshCountdown <= 0) {
                this.refreshData();
                this.refreshCountdown = 30;  // Reset countdown
            }
        }, 1000);
    };
    
    app.stopAutoRefresh = function() {
        console.log('Stopping auto-refresh');
        // Clear the interval
        if (this.refreshInterval) {
            clearInterval(this.refreshInterval);
            this.refreshInterval = null;
        }
    
        // Reset countdown and clear display
        this.refreshCountdown = 0;
        this.elements.refreshTimer.textContent = '';
        this.elements.autoRefreshSwitch.checked = false;
    };

    app.setupEventListeners = function() {
        console.log('Setting up event listeners...');
        this.elements.connectBtn.onclick = () => this.toggleConnection();
        this.elements.refreshBtn.onclick = () => this.refreshData();

        // Auto refresh toggle
        this.elements.autoRefreshSwitch.onchange = (e) => {
            this.toggleAutoRefresh(e.target.checked);
        };

        // Instance cards: chevron expand/collapse is handled via onclick in createInstanceCard
    };
    
    app.updateRefreshTimer = function() {
        // Only show countdown if auto-refresh is active
        if (this.elements.autoRefreshSwitch.checked && this.refreshCountdown > 0) {
            this.elements.refreshTimer.textContent = `(${this.refreshCountdown}s)`;
        } else {
            this.elements.refreshTimer.textContent = '';
        }
    };
    // Update the showPreferences method in app.js

    /**
     * Applies or removes dark mode by toggling the data-bs-theme attribute on <html>.
     * @param {boolean} enabled - Whether dark mode should be active.
     */
    /**
     * Applies or removes dark mode by toggling the data-bs-theme attribute on <html>.
     * @param {boolean} enabled
     */
    app.applyDarkMode = function(enabled) {
        document.documentElement.setAttribute('data-bs-theme', enabled ? 'dark' : 'light');
    };


    app.showPreferences = async function() {
        console.log('Showing preferences dialog');

        try {
            // Fetch latest preferences from server
            const response = await fetch('/api/preferences');
            if (!response.ok) throw new Error('Failed to load preferences');

            const prefs = await response.json();

            // Update the form fields with current values
            document.getElementById('startPort').value = prefs.port_range.start;
            document.getElementById('endPort').value = prefs.port_range.end;
            document.getElementById('logLevel').value = prefs.logging.level;
            document.getElementById('darkModeSwitch').checked = prefs.dark_mode === true;

            // Show the modal
            if (this.modals.preferences) {
                this.modals.preferences.show();
            } else {
                console.error('Preferences modal not initialized');
            }
        } catch (error) {
            console.error('Error loading preferences:', error);
            this.showError('Failed to load current preferences');
        }
    };

    // Update the savePreferences method to ensure we're using the correct structure
    app.savePreferences = async function() {
        console.log('Saving preferences');
        try {
            const startPort = parseInt(document.getElementById('startPort').value);
            const endPort = parseInt(document.getElementById('endPort').value);
            const logLevel = document.getElementById('logLevel').value;
            const darkMode = document.getElementById('darkModeSwitch').checked;
            // Validate values
            if (startPort >= endPort) {
                this.showError('Start port must be less than end port');
                return;
            }

            if (startPort < 1024 || endPort > 65535) {
                this.showError('Ports must be between 1024 and 65535');
                return;
            }

            // Create new preferences object matching backend structure
            const newPreferences = {
                port_range: {
                    start: startPort,
                    end: endPort
                },
                logging: {
                    level: logLevel,
                    format: "%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s"
                },
                dark_mode: darkMode
            };

            const response = await fetch('/api/preferences', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(newPreferences)
            });

            // Surface the backend validation message (HTTP 400) if any.
            if (!response.ok) {
                const errData = await response.json().catch(() => ({}));
                throw new Error(errData.error || 'Failed to save preferences');
            }

            // Apply modes immediately and persist local copy
            this.preferences = newPreferences;
            this.applyDarkMode(darkMode);

            // Hide modal and show success message
            if (this.modals.preferences) {
                this.modals.preferences.hide();
            }
            this.showSuccess('Preferences saved successfully');

        } catch (error) {
            console.error('Error saving preferences:', error);
            this.showError('Failed to save preferences: ' + error.message);
        }
    };

    // Update loadPreferences to match backend structure
    app.loadPreferences = async function() {
        console.log('Loading initial preferences');
        try {
            const response = await fetch('/api/preferences');
            if (!response.ok) throw new Error('Failed to load preferences');

            this.preferences = await response.json();
            console.log('Loaded preferences:', this.preferences);

            // Apply dark mode and compact mode on startup based on saved preferences
            this.applyDarkMode(this.preferences.dark_mode === true);

        } catch (error) {
            console.error('Error loading initial preferences:', error);
            // Use default values if loading fails
            this.preferences = {
                port_range: {
                    start: 60000,
                    end: 60100
                },
                logging: {
                    level: 'INFO',
                    format: "%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s"
                },
                dark_mode: false
            };
        }
    };


    // Handle switching between port forwarding modes
    app.handleModeChange = function() {
        // Get the containers for different modes
        const remotePortContainer = document.getElementById('remotePortContainer');
        const otherHostContainer = document.getElementById('otherHostContainer');
        const modeSelect = document.getElementById('modeSelect');
        
        // Show/hide containers based on selected mode
        if (modeSelect.value === 'local') {
            remotePortContainer.style.display = 'block';
            otherHostContainer.style.display = 'none';
        } else {
            remotePortContainer.style.display = 'none';
            otherHostContainer.style.display = 'block';
        }
    };

    // Custom port forwarding with support for both local and remote host modes
    app.startCustomPortForwarding = async function() {
        // Get the selected mode from the dropdown
        const mode = document.getElementById('modeSelect').value;
        const instanceId = this.selectedInstanceId;
        
        // Add this validation before showing loading
        if (mode === 'local') {
            const remotePort = document.getElementById('remotePort').value;
            if (!remotePort || !instanceId) {
                this.showError('Please specify a remote port');
                return;
            }
        } else {
            const remoteHost = document.getElementById('remoteHost').value;
            const remotePort = document.getElementById('otherRemotePort').value;
            if (!remoteHost || !remotePort || !instanceId) {
                this.showError('Please specify both remote host and port');
                return;
            }
        }
    
        // Show loading BEFORE preparing request data
        this.showLoading();
        
        try {
            let requestData = {
                profile: this.currentProfile,
                region: this.currentRegion,
                mode: mode
            };
    
            // Add appropriate parameters based on mode
            if (mode === 'local') {
                requestData.remote_port = document.getElementById('remotePort').value;
            } else {
                requestData.remote_host = document.getElementById('remoteHost').value;
                requestData.remote_port = document.getElementById('otherRemotePort').value;
            }
    
            const response = await fetch(`/api/custom-port/${instanceId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(requestData)
            });

            // On HTTP 400 the backend explains which field is invalid
            // (e.g. "Invalid remote host"): show that instead of a generic error.
            if (!response.ok) {
                const errData = await response.json().catch(() => ({}));
                throw new Error(errData.error || 'Failed to start port forwarding');
            }
            const result = await response.json();
            
            if (result.status === 'success') {
                // Create connection object based on mode
                const connectionData = {
                    id: result.connection_id,
                    instanceId: instanceId,
                    type: mode === 'local' ? 'Custom Port' : 'Remote Host Port',
                    localPort: result.local_port,
                    remotePort: result.remote_port,
                    remoteHost: result.remote_host,
                    timestamp: new Date(),
                    status: 'active'
                };
    
                this.addConnection(connectionData);
                
                // Show appropriate success message
                const successMessage = mode === 'local' 
                    ? `Port forwarding started (Local: ${result.local_port}, Remote: ${result.remote_port})`
                    : `Remote host port forwarding started (Local: ${result.local_port}, Remote: ${result.remote_host}:${result.remote_port})`;
                
                this.showSuccess(successMessage);
                this.modals.customPort.hide();
            }
        } catch (error) {
            this.showError('Port forwarding error: ' + error.message);
        } finally {
            this.hideLoading();
        }
    };
    
    // Render connections inline inside each expanded instance card
    app.renderConnections = function() {
        // Update active connections counter in the instances header
        const countActive = document.getElementById('countActive');
        if (countActive) countActive.textContent = this.connections.length;

        // Update per-instance connection indicator icon in the compact row
        this.instances.forEach(inst => {
            const indEl = document.getElementById(`iconn-ind-${inst.id}`);
            if (indEl) {
                const count = this.connections.filter(c => c.instanceId === inst.id).length;
                if (count > 0) {
                    indEl.innerHTML = `<span class="instance-conn-indicator" data-bs-toggle="tooltip" title="${count} active connection${count > 1 ? 's' : ''}">
                        <i class="bi bi-activity"></i>${count > 1 ? `<span class="conn-count">${count}</span>` : ''}
                    </span>`;
                } else {
                    indEl.innerHTML = '';
                }
            }
        });

        this.instances.forEach(inst => {
            const el = document.getElementById(`iconns-${inst.id}`);
            if (!el) return;

            const conns = this.connections.filter(c => c.instanceId === inst.id);
            if (conns.length === 0) { el.innerHTML = ''; return; }

            const header = `
                <div class="d-flex align-items-center gap-1 mt-2 mb-1">
                    <i class="bi bi-activity" style="font-size:0.75rem;color:var(--ssm-accent)"></i>
                    <small class="fw-semibold text-muted" style="font-size:0.75rem;text-transform:uppercase;letter-spacing:0.04em">Active connections</small>
                </div>`;

            el.innerHTML = header + conns.map(conn => {
                const ts    = new Date(conn.timestamp).toLocaleTimeString();
                const color = this.getConnectionTypeColor(conn.type);
                const badgeClass = color.startsWith('#') ? 'badge' : `badge bg-${color}`;
                const badgeStyle = color.startsWith('#') ? `background-color:${color};color:#fff` : '';

                // Port info: local port + remote port + optional clickable link.
                // Ports come from the backend response: escaped like any other
                // server-provided value.
                const localPort  = escapeHtml(conn.localPort);
                const remotePort = escapeHtml(conn.remotePort);
                let portInfo = '';
                if (conn.localPort) {
                    portInfo = `<span class="text-muted ms-1">local&nbsp;${localPort}`;
                    if (conn.remotePort) portInfo += `&nbsp;·&nbsp;remote&nbsp;${remotePort}`;
                    portInfo += `</span>`;

                    // Clickable localhost link for Custom Port / Remote Host Port only
                    if (conn.type === 'Custom Port' || conn.type === 'Remote Host Port') {
                        const proto = (conn.remotePort === 443 || conn.remotePort === '443') ? 'https' : 'http';
                        portInfo += `&nbsp;<a href="${proto}://localhost:${localPort}"
                                           target="_blank"
                                           class="conn-link"
                                           onclick="event.stopPropagation()">
                                            <i class="bi bi-box-arrow-up-right" style="font-size:0.7rem"></i>&nbsp;localhost:${localPort}
                                         </a>`;
                    }
                }

                return `
                    <div class="instance-conn-item d-flex align-items-center justify-content-between mt-1">
                        <div class="d-flex align-items-center gap-2 flex-wrap">
                            <span class="${badgeClass}" style="${badgeStyle}">${escapeHtml(conn.type)}</span>
                            <small class="text-muted d-flex align-items-center gap-1">
                                <i class="bi bi-clock" style="font-size:0.7rem"></i>${ts}
                            </small>
                            ${portInfo}
                        </div>
                        <button class="btn btn-sm btn-outline-danger py-0 px-1 ms-1 flex-shrink-0"
                                onclick="app.terminateConnection(${jsArg(conn.id)})">
                            <i class="bi bi-x-lg" style="font-size:0.7rem"></i>
                        </button>
                    </div>
                `;
            }).join('');
        });
    };
    
    // Aggiorna la funzione getConnectionTypeColor per gestire il nuovo tipo
    app.getConnectionTypeColor = function(type) {
        const colors = {
            'SSH': 'dark',
            'RDP': 'primary',
            'Custom Port': '#800080',
            'Remote Host Port': '#800080'  // Stesso colore del Custom Port
        };
        return colors[type] || 'secondary';
    };

    app.startConnectionMonitoring = function() {
        console.log('Starting connection monitoring');
        // Esegui il check ogni 2 secondi
        if (this.monitoringInterval) {
            clearInterval(this.monitoringInterval);
        }
        this.monitoringInterval = setInterval(() => this.checkConnections(), 2000);
    },
    
    app.checkConnections = async function() {
        if (!this.isConnected || this.connections.length === 0) return;
    
        try {
            const response = await fetch('/api/active-connections');
            if (!response.ok) throw new Error('Failed to check connections');
            
            const activeConnections = await response.json();
            const activeIds = new Set(activeConnections.map(c => c.connection_id));
            
            // Rimuovi le connessioni che non sono più attive
            const previousCount = this.connections.length;
            this.connections = this.connections.filter(conn => {
                const isActive = activeIds.has(conn.id);
                if (!isActive) {
                    console.log(`Connection ${conn.id} is no longer active`);
                    this.showToast(`Connection to ${this.getInstanceName(conn.instanceId)} was terminated`, 'warning');
                }
                return isActive;
            });
    
            // Se il numero di connessioni è cambiato, aggiorna l'UI
            if (previousCount !== this.connections.length) {
                this.renderConnections();
                this.updateCounters();
            }
        } catch (error) {
            console.error('Error checking connections:', error);
        }
    },

    /**
     * Shows the About modal and fetches the current app version from the backend.
     * Version is loaded on every open to always reflect the running build.
     */
    app.showAbout = function() {
        if (this.modals.about) {
            // Fetch version from backend and update the version label before showing
            fetch('/api/version')
                .then(response => response.json())
                .then(data => {
                    const el = document.getElementById('aboutVersion');
                    if (el) {
                        el.textContent = `Version ${data.version}`;
                    }
                })
                .catch(() => {
                    const el = document.getElementById('aboutVersion');
                    if (el) el.textContent = 'Version unknown';
                });
            this.modals.about.show();
        } else {
            console.error('About modal not initialized');
        }
    };
    app.showLoading = function() {
        if (this.elements.loadingOverlay) {
            // Se c'è un modal aperto, aggiungi la classe modal-loading
            const openModals = document.querySelectorAll('.modal.show');
            openModals.forEach(modal => {
                modal.classList.add('modal-loading');
            });
            
            this.elements.loadingOverlay.classList.remove('d-none');
        }
    };
    
    app.hideLoading = function() {
        if (this.elements.loadingOverlay) {
            // Rimuovi la classe modal-loading da tutti i modal
            const openModals = document.querySelectorAll('.modal.show');
            openModals.forEach(modal => {
                modal.classList.remove('modal-loading');
            });
            
            this.elements.loadingOverlay.classList.add('d-none');
        }
    };
   
    

// ---------------------------------------------------------------------------
// File Transfer methods
// ---------------------------------------------------------------------------

/**
 * Opens the File Transfer modal for the given instance.
 * Checks SCP availability and shows an installation guide if missing.
 * @param {string} instanceId
 * @param {string} instanceName
 */
app.openFileTransfer = async function(instanceId, instanceName) {
    this.currentTransferInstanceId = instanceId;
    this.currentTransferInstanceName = instanceName;

    // Reset modal to clean state before showing
    this.resetTransferModal();
    document.getElementById('ftInstanceName').textContent = instanceName || instanceId;

    if (this.modals.fileTransfer) {
        this.modals.fileTransfer.show();
    }

    // Check SCP availability asynchronously after the modal is visible
    try {
        const res  = await fetch('/api/check-scp');
        const data = await res.json();
        document.getElementById('ftScpWarning').style.display = data.available ? 'none' : 'block';
        document.getElementById('ftTransferBtn').disabled = !data.available;
    } catch (e) {
        console.error('SCP check failed:', e);
    }
};

/**
 * Switches the transfer direction between 'upload' and 'download',
 * toggling button styles and showing the relevant form fields.
 * @param {'upload'|'download'} direction
 */
app.setTransferDirection = function(direction) {
    this.transferDirection = direction;
    const uploadBtn     = document.getElementById('ftBtnUpload');
    const downloadBtn   = document.getElementById('ftBtnDownload');
    const uploadFields  = document.getElementById('ftUploadFields');
    const downloadFields = document.getElementById('ftDownloadFields');

    if (direction === 'upload') {
        uploadBtn.className   = 'btn btn-primary flex-fill ft-dir-btn';
        downloadBtn.className = 'btn btn-outline-secondary flex-fill ft-dir-btn';
        uploadFields.style.display  = 'block';
        downloadFields.style.display = 'none';
    } else {
        downloadBtn.className = 'btn btn-primary flex-fill ft-dir-btn';
        uploadBtn.className   = 'btn btn-outline-secondary flex-fill ft-dir-btn';
        downloadFields.style.display = 'block';
        uploadFields.style.display  = 'none';
    }

    // Reset progress UI when switching direction so a previous completed/failed
    // transfer does not leave the button in a "Done" or disabled state.
    this._resetTransferProgressUI();
};

/**
 * Opens a native file or folder dialog (via the Flask /api/file-dialog route
 * which delegates to pywebview) and puts the selected path into an input field.
 * @param {string} inputId - ID of the <input> to populate.
 * @param {'open'|'folder'} type - Dialog type.
 */
app.browseFile = async function(inputId, type) {
    try {
        const res  = await fetch('/api/file-dialog', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ type }),
        });
        const data = await res.json();
        if (data.path) {
            document.getElementById(inputId).value = data.path;
        }
    } catch (e) {
        console.error('File dialog error:', e);
    }
};

/**
 * Validates the form, sends the transfer request to the backend,
 * and starts polling for progress.
 */
app.startTransfer = async function() {
    const instanceId = this.currentTransferInstanceId;
    if (!instanceId) return;

    const direction  = this.transferDirection;
    const remoteUser = (document.getElementById('ftRemoteUser').value || '').trim();
    const keyPath    = (document.getElementById('ftKeyPath').value || '').trim();

    let localPath, remotePath;
    if (direction === 'upload') {
        localPath  = (document.getElementById('ftLocalFile').value || '').trim();
        remotePath = (document.getElementById('ftRemoteDestPath').value || '').trim();
    } else {
        remotePath = (document.getElementById('ftRemoteFilePath').value || '').trim();
        localPath  = (document.getElementById('ftLocalDestFolder').value || '').trim();
    }

    if (!remoteUser || !localPath || !remotePath) {
        this.showError('Please fill in all required fields.');
        return;
    }

    // Reveal progress section and lock the form for the duration of the transfer
    const pbEl = document.getElementById('ftProgressBar');
    pbEl.style.width = '0%';
    pbEl.textContent = '0%';
    pbEl.className = 'progress-bar progress-bar-striped progress-bar-animated bg-primary';

    document.getElementById('ftProgress').style.display = 'block';
    document.getElementById('ftTransferBtn').style.display = 'none';
    document.getElementById('ftCancelBtn').style.display = 'inline-block';
    document.getElementById('ftProgressMsg').textContent = 'Starting…';
    document.getElementById('ftProgressSpeed').textContent = '';
    document.getElementById('ftProgressEta').textContent = '';
    document.getElementById('ftProgressFile').textContent =
        direction === 'upload'
            ? localPath.split(/[\\/]/).pop()
            : remotePath.split('/').pop();

    try {
        const res  = await fetch(`/api/transfer/${instanceId}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                direction,
                remote_user: remoteUser,
                key_path:    keyPath,
                local_path:  localPath,
                remote_path: remotePath,
                profile:     this.currentProfile,
                region:      this.currentRegion,
            }),
        });
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || 'Failed to start transfer');

        this.activeTransferId = data.transfer_id;
        this.pollTransferProgress();
    } catch (e) {
        this.showError('Transfer error: ' + e.message);
        this._resetTransferProgressUI();
    }
};

/**
 * Polls /api/transfer-progress every 500 ms and updates the progress bar.
 * Stops automatically when status is 'completed', 'error', or 'cancelled'.
 */
app.pollTransferProgress = function() {
    if (this.transferPollTimer) clearTimeout(this.transferPollTimer);

    const poll = async () => {
        if (!this.activeTransferId) return;
        try {
            const res  = await fetch(`/api/transfer-progress/${this.activeTransferId}`);
            const data = await res.json();

            const pbEl = document.getElementById('ftProgressBar');
            const pct  = data.progress || 0;
            pbEl.style.width = `${pct}%`;
            pbEl.textContent = `${pct}%`;
            document.getElementById('ftProgressMsg').textContent   = data.message || '';
            document.getElementById('ftProgressSpeed').textContent = data.speed   || '';
            document.getElementById('ftProgressEta').textContent   = data.eta ? `ETA ${data.eta}` : '';

            if (data.status === 'completed') {
                pbEl.className = 'progress-bar bg-success';
                pbEl.style.width = '100%';
                pbEl.textContent = '100%';
                document.getElementById('ftCancelBtn').style.display = 'none';
                const transferBtn = document.getElementById('ftTransferBtn');
                transferBtn.style.display = 'inline-block';
                transferBtn.innerHTML = '<i class="bi bi-check-circle me-1"></i>Done';
                transferBtn.disabled = true;
                this.showSuccess('File transfer completed successfully!');
                this.activeTransferId = null;
                return;
            }

            if (data.status === 'error') {
                pbEl.className = 'progress-bar bg-danger';
                document.getElementById('ftProgressMsg').textContent = data.message || 'Transfer failed.';
                this.showError('Transfer failed: ' + data.message);
                this._resetTransferProgressUI();
                this.activeTransferId = null;
                return;
            }

            if (data.status === 'cancelled') {
                this.activeTransferId = null;
                return;
            }

            // Still in progress — schedule next poll
            this.transferPollTimer = setTimeout(poll, 500);
        } catch (e) {
            console.error('Progress poll error:', e);
            this.transferPollTimer = setTimeout(poll, 1000);
        }
    };

    poll();
};

/**
 * Cancels the active transfer (if any) by calling DELETE /api/transfer/<id>.
 */
app.cancelTransfer = async function() {
    if (!this.activeTransferId) return;
    if (this.transferPollTimer) clearTimeout(this.transferPollTimer);
    try {
        await fetch(`/api/transfer/${this.activeTransferId}`, { method: 'DELETE' });
    } catch (e) { /* best-effort */ }
    this.activeTransferId = null;
    this._resetTransferProgressUI();
};

/**
 * Resets all modal inputs and state to their initial values.
 * Called when the modal opens (fresh start) or is dismissed.
 */
app.resetTransferModal = function() {
    this.transferDirection = 'upload';
    if (this.transferPollTimer) clearTimeout(this.transferPollTimer);

    // Direction buttons — reset to Upload selected
    document.getElementById('ftBtnUpload').className   = 'btn btn-primary flex-fill ft-dir-btn';
    document.getElementById('ftBtnDownload').className = 'btn btn-outline-secondary flex-fill ft-dir-btn';
    document.getElementById('ftUploadFields').style.display  = 'block';
    document.getElementById('ftDownloadFields').style.display = 'none';

    // Clear all path inputs; keep remote user default
    ['ftLocalFile', 'ftRemoteDestPath', 'ftRemoteFilePath', 'ftLocalDestFolder', 'ftKeyPath']
        .forEach(id => {
            const el = document.getElementById(id);
            if (el) el.value = '';
        });
    document.getElementById('ftRemoteUser').value = 'ec2-user';
    document.getElementById('ftScpWarning').style.display = 'none';

    this._resetTransferProgressUI();
};

/**
 * Resets only the progress section and the Transfer/Cancel buttons.
 * @private
 */
app._resetTransferProgressUI = function() {
    document.getElementById('ftProgress').style.display = 'none';
    const btn = document.getElementById('ftTransferBtn');
    btn.style.display = 'inline-block';
    btn.innerHTML = '<i class="bi bi-send me-1"></i>Transfer';
    btn.disabled = false;
    document.getElementById('ftCancelBtn').style.display = 'none';
};

// Initialize app when document is ready
document.addEventListener('DOMContentLoaded', () => app.init());

