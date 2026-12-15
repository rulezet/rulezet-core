import TagFields from './TagFields.js';

const TagCreateModal = {
    components: { TagFields },
    props: {
        csrf: {
            type: String,
            required: true
        }
    },
    emits: ['tag-created'],
    delimiters: ['[[', ']]'],
    setup(props, { emit }) {
        const initialState = {
            name: '',
            source: 'Manual',
            external_id: '',
            description: '',
            color: '#3b82f6',
            icon: 'fa-tag',
            visibility: 'private'
        };

        const newTag = Vue.ref({ ...initialState });
        const isSubmitting = Vue.ref(false);
        const errorMessage = Vue.ref('');

        const resetForm = () => {
            newTag.value = { ...initialState };
            errorMessage.value = '';
        };

        const saveNewTag = async () => {
            if (!newTag.value.name.trim()) return;

            isSubmitting.value = true;
            errorMessage.value = '';

            try {
                const response = await fetch('/tags/create_tag', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': props.csrf
                    },
                    body: JSON.stringify(newTag.value)
                });

                const result = await response.json();

                if (response.ok && response.status === 200 && result.tag) {
                    const modalElement = document.getElementById('add_tag_modal_');
                    const modalInstance = bootstrap.Modal.getOrCreateInstance(modalElement);
                    if (modalInstance) modalInstance.hide();
                    emit('tag-created', result.tag);
                    resetForm();
                } else {
                    errorMessage.value = result.message || "Failed to create tag.";
                }
            } catch (error) {
                errorMessage.value = "Connection error. Please try again.";
            } finally {
                isSubmitting.value = false;
            }
        };

        return {
            newTag,
            saveNewTag,
            isSubmitting,
            resetForm,
            errorMessage
        };
    },
    template: `
    <div class="modal fade tag-modal" id="add_tag_modal_" tabindex="-1" aria-hidden="true">
        <div class="modal-dialog modal-dialog-centered modal-lg">
            <div class="modal-content">
                <div class="modal-header">
                    <div>
                        <h5 class="modal-title mb-0">New tag</h5>
                        <p class="modal-sub">Classify and organise your rules and bundles</p>
                    </div>
                    <button type="button" class="btn-close shadow-none" data-bs-dismiss="modal" aria-label="Close" @click="resetForm"></button>
                </div>
                <div class="modal-body">
                    <div v-if="errorMessage" class="tm-error"><i class="fa-solid fa-triangle-exclamation"></i>[[ errorMessage ]]</div>
                    <tag-fields v-model:tag="newTag" :show-source="true"></tag-fields>
                </div>
                <div class="modal-footer">
                    <button type="button" class="tm-btn" data-bs-dismiss="modal" @click="resetForm">Cancel</button>
                    <button type="button" class="tm-btn tm-btn--primary" @click="saveNewTag" :disabled="!(newTag.name || '').trim() || isSubmitting">
                        <span v-if="isSubmitting" class="spinner-border spinner-border-sm"></span>
                        <i v-else class="fa-solid fa-plus"></i>Create tag
                    </button>
                </div>
            </div>
        </div>
    </div>
    `
};

export default TagCreateModal;