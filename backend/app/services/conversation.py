from app.models.state import WishesState


class ConversationEngine:
    """Determines what information is still missing and what to ask next."""

    def get_next_question(self, state: WishesState) -> str | None:
        """Return the next question for missing required information."""

        if state.full_name is None:
            return "What is your full name?"

        if state.home_address is None:
            return "What is your home address?"

        if state.covers_worldwide_assets is None:
            return "Should this document cover your assets worldwide?"

        if state.has_children is None:
            return "Do you have any children?"

        if state.has_children is True and not state.children:
            return "What are the names of your children?"

        if state.executor.name is None:
            return "Who would you like to name as your executor?"

        if state.executor.relationship is None:
            return "What is your relationship to your executor?"

        if state.specific_gifts is None:
            return "Do you have any specific gifts you would like to include?"

        # Additional wishes:
        #
        # None + None  -> user has not answered yet
        # False        -> user explicitly has no additional wishes
        # True + text  -> user provided additional wishes
        #
        # If additional_wishes already contains text, treat it as
        # confirmed even if has_additional_wishes was not explicitly set.
        if (
            state.has_additional_wishes is None
            and state.additional_wishes is None
        ):
            return "Do you have any additional wishes you would like to include?"

        if (
            state.has_additional_wishes is True
            and state.additional_wishes is None
        ):
            return "What additional wishes would you like to include?"

        return None

    def is_complete(self, state: WishesState) -> bool:
        """Return True when all required information is confirmed."""

        return self.get_next_question(state) is None