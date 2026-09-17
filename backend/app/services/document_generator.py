from app.models.state import WishesState


class DocumentGenerator:
    """Generates the fictional Personal Wishes Document from structured state."""

    def generate(self, state: WishesState) -> str:
        """
        Generate a readable draft using only confirmed structured state.

        Missing values are displayed explicitly rather than being inferred.
        """

        lines = [
            "# FICTIONAL PERSONAL WISHES DOCUMENT",
            "",
            "**NOT LEGAL ADVICE**",
            "",
            "This document is a fictional draft generated from the "
            "information confirmed by the user.",
            "",
            "## Personal Information",
            "",
            f"**Full Name:** {self._value(state.full_name)}",
            f"**Home Address:** {self._value(state.home_address)}",
            "",
            "## Worldwide Assets",
            "",
            f"**Covers Worldwide Assets:** "
            f"{self._boolean_value(state.covers_worldwide_assets)}",
            "",
            "## Children",
            "",
            f"**Has Children:** "
            f"{self._boolean_value(state.has_children)}",
        ]

        # ---------------------------------------------------------
        # Children
        # ---------------------------------------------------------
        if state.children:
            lines.extend(
                [
                    "",
                    "**Children:**",
                    *[f"- {child}" for child in state.children],
                ]
            )

        elif state.has_children is False:
            lines.extend(
                [
                    "",
                    "**Children:** None",
                ]
            )

        else:
            lines.extend(
                [
                    "",
                    "**Children:** Not yet provided",
                ]
            )

        # ---------------------------------------------------------
        # Executor
        # ---------------------------------------------------------
        lines.extend(
            [
                "",
                "## Executor",
                "",
                f"**Name:** {self._value(state.executor.name)}",
                f"**Relationship:** "
                f"{self._value(state.executor.relationship)}",
            ]
        )

        # ---------------------------------------------------------
        # Specific Gifts
        # ---------------------------------------------------------
        lines.extend(
            [
                "",
                "## Specific Gifts",
                "",
            ]
        )

        if state.specific_gifts is None:
            # User has not answered the question yet.
            lines.append("_Not yet provided_")

        elif not state.specific_gifts:
            # User explicitly confirmed that there are no gifts.
            lines.append("_None specified_")

        else:
            # User provided one or more specific gifts.
            lines.extend(
                f"- {gift}" for gift in state.specific_gifts
            )

        # ---------------------------------------------------------
        # Additional Wishes
        # ---------------------------------------------------------
        lines.extend(
            [
                "",
                "## Additional Wishes",
                "",
                self._value(state.additional_wishes),
                "",
            ]
        )

        return "\n".join(lines)

    @staticmethod
    def _value(value: str | None) -> str:
        """Display missing information explicitly."""

        return value if value is not None else "Not yet provided"

    @staticmethod
    def _boolean_value(value: bool | None) -> str:
        """
        Display boolean state without treating unknown as false.
        """

        if value is None:
            return "Not yet confirmed"

        return "Yes" if value else "No"