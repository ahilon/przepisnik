"""Validate live recipe links and resolve their quantities for a whole variant."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from math import isfinite
from typing import TYPE_CHECKING

from przepisnik.core.models import ResolvedComponent
from przepisnik.errors import StoreError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from przepisnik.core.models import Ingredient, Recipe, RecipeComponent, VariantKind


class RecipeComponentError(StoreError):
    """A component is missing, incompatible or would make a recipe depend on itself."""


class RecipeComponents:
    """Resolve recipe links through a lookup bound to the current transaction."""

    def __init__(self, lookup: Callable[[str], Recipe | None]) -> None:
        """Use a lookup for recipes in the active collection.

        Args:
            lookup: Function that loads a recipe by ID or returns None.
        """
        self._lookup = lookup

    def ordered_recipes(self, recipes: Iterable[Recipe]) -> dict[str, Recipe]:
        """Validate references and return dependencies before the recipes that use them.

        Args:
            recipes: Starting recipes, which take precedence over stored versions.

        Returns:
            dict[str, Recipe]: All reachable recipes in dependency order.

        Raises:
            RecipeComponentError: If a destination variant is missing or recipes form a cycle.
        """
        known = {recipe.id: recipe for recipe in recipes}
        pending = list(known.values())
        graph: TopologicalSorter[str] = TopologicalSorter()
        while pending:
            recipe = pending.pop()
            graph.add(recipe.id)
            for variant in recipe.variants.values():
                for link in variant.components:
                    target = known.get(link.recipe_id)
                    if target is None:
                        target = self._source(link.recipe_id)
                        known[target.id] = target
                        pending.append(target)
                    if link.variant not in target.variants:
                        raise RecipeComponentError(
                            f"Przepis „{target.title}” nie ma podpiętego wariantu "
                            f"„{link.variant.label}”."
                        )
                    graph.add(recipe.id, target.id)
        try:
            return {identity: known[identity] for identity in graph.static_order()}
        except CycleError as exc:
            raise RecipeComponentError("Podpięcie utworzyłoby cykl między przepisami.") from exc

    def resolve(self, links: list[RecipeComponent]) -> list[ResolvedComponent]:
        """Expand linked recipes and sum portions where paths use the same source variant.

        Args:
            links: Portions used by the consuming variant at its saved yield.

        Returns:
            list[ResolvedComponent]: Scaled ingredients and original steps for each source.

        Raises:
            RecipeComponentError: If a reference or scaled amount is invalid.
        """
        quantities: dict[str, dict[VariantKind, float]] = {}
        for link in links:
            variants = quantities.setdefault(link.recipe_id, {})
            variants[link.variant] = variants.get(link.variant, 0) + link.portions

        sources = self.ordered_recipes(self._source(identity) for identity in quantities)
        for identity in reversed(sources):
            for kind, portions in quantities.get(identity, {}).items():
                variant = sources[identity].variants.get(kind)
                if variant is None:
                    raise RecipeComponentError(f"Brakuje wariantu „{kind.label}” w przepisie.")
                for link in variant.components:
                    target = quantities.setdefault(link.recipe_id, {})
                    extra = portions / variant.servings * link.portions
                    target[link.variant] = target.get(link.variant, 0) + extra

        resolved = []
        for identity, variants in quantities.items():
            source = sources[identity]
            for kind, portions in variants.items():
                variant = source.variants[kind]
                if not isfinite(portions) or portions <= 0:
                    raise RecipeComponentError("Nie można przeliczyć porcji podpiętego przepisu.")
                factor = portions / variant.servings
                resolved.append(
                    ResolvedComponent(
                        recipe_id=identity,
                        variant=kind,
                        title=source.title,
                        portions=portions,
                        ingredients=[
                            self._scale(ingredient, factor) for ingredient in variant.ingredients
                        ],
                        steps=source.steps_for(kind),
                    )
                )
        return resolved

    def _source(self, recipe_id: str) -> Recipe:
        """Load a recipe or raise a message identifying a broken reference.

        Args:
            recipe_id: Stable identity of the linked recipe.

        Returns:
            Recipe: The currently stored source.

        Raises:
            RecipeComponentError: If the recipe is absent.
        """
        source = self._lookup(recipe_id)
        if source is None:
            raise RecipeComponentError(f"Nie znaleziono podpiętego przepisu ({recipe_id}).")
        return source

    @staticmethod
    def _scale(ingredient: Ingredient, factor: float) -> Ingredient:
        """Scale both quantities and discard raw text containing the old measurement.

        Args:
            ingredient: Original source ingredient.
            factor: Requested fraction of the source yield.

        Returns:
            Ingredient: Ingredient for the requested yield.

        Raises:
            RecipeComponentError: If the scaled quantity is outside the numeric range.
        """
        if factor == 1 or (ingredient.amount is None and ingredient.metric_amount is None):
            return ingredient
        amount = None if ingredient.amount is None else ingredient.amount * factor
        metric = None if ingredient.metric_amount is None else ingredient.metric_amount * factor
        if any(value is not None and not isfinite(value) for value in (amount, metric)):
            raise RecipeComponentError("Nie można przeliczyć ilości podpiętego składnika.")
        return ingredient.model_copy(
            update={"amount": amount, "metric_amount": metric, "raw": None}
        )
