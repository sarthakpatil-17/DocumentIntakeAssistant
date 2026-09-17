from copy import deepcopy

from app.models.llm import WishesUpdates
from app.models.state import WishesState


class StateManager:
    """Applies validated updates to the structured application state."""

    def apply_updates(
        self,
        state: WishesState,
        updates: WishesUpdates,
    ) -> WishesState:
        """Apply only explicitly provided updates and preserve existing state."""

        new_state = deepcopy(state)

        if updates.full_name is not None:
            new_state.full_name = updates.full_name

        if updates.home_address is not None:
            new_state.home_address = updates.home_address

        if updates.covers_worldwide_assets is not None:
            new_state.covers_worldwide_assets = updates.covers_worldwide_assets

        if updates.has_children is not None:
            new_state.has_children = updates.has_children

        if updates.children is not None:
            new_state.children = list(updates.children)

        if updates.executor is not None:
            if updates.executor.name is not None:
                new_state.executor.name = updates.executor.name

            if updates.executor.relationship is not None:
                new_state.executor.relationship = updates.executor.relationship

        if updates.specific_gifts is not None:
            new_state.specific_gifts = list(updates.specific_gifts)

        if updates.has_additional_wishes is not None:
            new_state.has_additional_wishes = updates.has_additional_wishes

        if updates.additional_wishes is not None:
            new_state.additional_wishes = updates.additional_wishes

        return new_state