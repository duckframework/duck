"""
Composable, async-friendly querysets built on SQLAlchemy 2.0 statements.

A `QuerySet` is a thin, immutable wrapper around a SQLAlchemy `Select`. Every
chaining method returns a new queryset, and terminal methods run the query on
a session. Plain names (`all`, `get`, `count`, ...) work with a sync `Session`,
and their `async_` twins (`async_all`, `async_get`, ...) with an `AsyncSession`.

Example:
    queryset = (
        QuerySet(Event, session)
        .filter(is_published=True, price__gte=10)
        .filter(Q(title__icontains="night") | Q(venue__name__icontains="club"))
        .order_by("-created_at")
        .prefetch("tags")
    )
    events = await queryset.async_all()  # AsyncSession
    events = queryset.all()  # sync Session
    page = await queryset.async_paginate(page=2, per_page=20)

Anything the lookups cannot express can be done with raw SQLAlchemy
expressions in `filter()`, the `apply()` hook, or the `statement` attribute.
"""

import copy
import math

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from inspect import iscoroutinefunction
from typing import Any, ClassVar

from sqlalchemy import (
    Select,
    and_,
    delete,
    extract,
    false,
    func,
    inspect,
    not_,
    or_,
    select,
    true,
    update,
)
from sqlalchemy import orm
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import RelationshipProperty, Session

from duck.db.fields import EMPTY_VALUES, BooleanField
from duck.db.exceptions import ObjectDoesNotExist, MultipleObjectsReturned, FieldError


AND = "AND"
OR = "OR"

# Default per page
DEFAULT_PER_PAGE = 20

# Fetching two rows is enough to detect duplicates in get()
GET_LIMIT = 2

# Path separator
PATH_SEPARATOR = "__"

# Either kind of SQLAlchemy session
AnySession = Session | AsyncSession

# Built-in lookups map a name to a function (column, value) -> expression
LOOKUPS: dict[str, Callable[[Any, Any], Any]] = {
    "exact": lambda col, val: col.is_(None) if val is None else col == val,
    "ne": lambda col, val: col.is_not(None) if val is None else col != val,
    "iexact": lambda col, val: func.lower(col) == str(val).lower(),
    "contains": lambda col, val: col.contains(val, autoescape=True),
    "icontains": lambda col, val: col.icontains(val, autoescape=True),
    "startswith": lambda col, val: col.startswith(val, autoescape=True),
    "istartswith": lambda col, val: col.istartswith(val, autoescape=True),
    "endswith": lambda col, val: col.endswith(val, autoescape=True),
    "iendswith": lambda col, val: col.iendswith(val, autoescape=True),
    "in": lambda col, val: col.in_(list(val)),
    "gt": lambda col, val: col > val,
    "gte": lambda col, val: col >= val,
    "lt": lambda col, val: col < val,
    "lte": lambda col, val: col <= val,
    "range": lambda col, val: col.between(*val),
    "isnull": lambda col, val: col.is_(None) if val else col.is_not(None),
    "regex": lambda col, val: col.regexp_match(val),
    "iregex": lambda col, val: col.regexp_match(val, flags="i"),
    "year": lambda col, val: extract("year", col) == val,
    "month": lambda col, val: extract("month", col) == val,
    "day": lambda col, val: extract("day", col) == val,
}

# Lookups whose values are converted with the field's own `to_python`
CONVERTED_LOOKUPS = frozenset({"exact", "ne", "gt", "gte", "lt", "lte"})
LIST_LOOKUPS = frozenset({"in", "range"})
INTEGER_LOOKUPS = frozenset({"year", "month", "day"})


def register_lookup(name: str) -> Callable:
    """
    Register a custom lookup usable in every queryset.

    Args:
        name: Lookup suffix, e.g. "year" for `created_at__year`.

    Returns:
        A decorator for a function `(column, value) -> expression`.
    """

    def decorator(function: Callable[[Any, Any], Any]) -> Callable:
        LOOKUPS[name] = function

        # Return the function
        return function

    return decorator


def resolve_attribute(model: type, name: str) -> Any:
    """
    Return a mapped attribute of a model by name.

    Args:
        model: Mapped model class.
        name: Attribute name, or "pk" for the primary key.

    Returns:
        The instrumented attribute.

    Raises:
        FieldError: If the model has no such attribute.
    """
    if name == "pk":
        mapper = inspect(model)
        name = mapper.get_property_by_column(mapper.primary_key[0]).key

    attribute = getattr(model, name, None)

    if attribute is None or not hasattr(attribute, "__clause_element__"):
        raise FieldError(f"{model.__name__} has no field {name!r}.")

    return attribute


def resolve_path(
    model: type, parts: list[str], lookup: Callable[[Any, Any], Any], value: Any
) -> Any:
    """
    Build a condition, following relationships with EXISTS subqueries.

    Args:
        model: Model the first part belongs to.
        parts: Attribute path, e.g. ["venue", "name"].
        lookup: Function turning (column, value) into an expression.
        value: Value passed to the lookup.

    Returns:
        A SQLAlchemy boolean expression.

    Raises:
        FieldError: If a path part is unknown or not a relationship.
    """
    attribute = resolve_attribute(model, parts[0])

    if len(parts) == 1:
        return lookup(attribute, value)

    relationship = getattr(attribute, "property", None)

    if not isinstance(relationship, RelationshipProperty):
        raise FieldError(f"{model.__name__}.{parts[0]} is not a relationship.")

    # Recurse into the related model and wrap the result in EXISTS
    inner = resolve_path(relationship.mapper.class_, parts[1:], lookup, value)

    if relationship.uselist:
        return attribute.any(inner)

    return attribute.has(inner)


def build_condition(model: type, key: str, value: Any, lookups: Mapping[str, Callable]) -> Any:
    """
    Turn a Django-style `field__lookup=value` pair into an expression.

    Args:
        model: Model the key is resolved against.
        key: Lookup key such as "title__icontains" or "venue__name".
        value: Value to compare against.
        lookups: Registry of available lookups.

    Returns:
        A SQLAlchemy boolean expression.
    """
    parts = key.split(PATH_SEPARATOR)
    lookup_name = "exact"

    # A trailing lookup name is split off the attribute path
    if len(parts) > 1 and parts[-1] in lookups:
        lookup_name = parts.pop()

    return resolve_path(model, parts, lookups[lookup_name], value)


def build_ordering(model: type, spec: Any) -> Any:
    """
    Convert an ordering spec into a SQLAlchemy ordering clause.

    Args:
        model: Model the spec is resolved against.
        spec: "name", "-name", "?" for random, or a SQLAlchemy expression.

    Returns:
        An ordering clause.
    """
    if not isinstance(spec, str):
        return spec

    if spec == "?":
        return func.random()

    column = resolve_attribute(model, spec.lstrip("-+"))

    return column.desc() if spec.startswith("-") else column.asc()


def build_loader(model: type, path: str, strategy: str) -> Any:
    """
    Build a chained loader option for a relationship path.

    Args:
        model: Model the path starts from.
        path: Relationship path such as "venue__owner".
        strategy: Name of a `sqlalchemy.orm` loader, e.g. "selectinload".

    Returns:
        A loader option.
    """
    option = None
    current = model

    for part in path.split(PATH_SEPARATOR):
        attribute = resolve_attribute(current, part)

        # The first step is a function, later steps chain as methods
        if option is None:
            option = getattr(orm, strategy)(attribute)
        else:
            option = getattr(option, strategy)(attribute)

        current = attribute.property.mapper.class_

    return option


class Q:
    """
    Composable condition that supports `&`, `|` and `~`.

    Children may be lookup pairs given as keyword arguments, other `Q`
    objects, or raw SQLAlchemy expressions.

    Example:
        Q(is_published=True) & (Q(price__lt=5) | ~Q(title__startswith="VIP"))
    """

    def __init__(self, *conditions: Any, **lookups: Any) -> None:
        """
        Combine the given conditions with AND.

        Args:
            *conditions: `Q` objects or raw SQLAlchemy expressions.
            **lookups: Django-style lookups.
        """
        self.children: list[Any] = [*conditions, *lookups.items()]
        self.connector = AND
        self.negated = False

    @classmethod
    def combine(cls, connector: str, children: list[Any], negated: bool = False) -> "Q":
        """
        Build a Q from existing children.

        Args:
            connector: Either AND or OR.
            children: Lookup pairs, `Q` objects or raw expressions.
            negated: Whether the combined condition is negated.

        Returns:
            The combined Q.
        """
        query = cls()
        query.children = list(children)
        query.connector = connector
        query.negated = negated

        # Return the final query
        return query

    def __and__(self, other: Any) -> "Q":
        """
        Combine with another condition using AND.
        """
        return self.combine(AND, [self, other])

    def __or__(self, other: Any) -> "Q":
        """
        Combine with another condition using OR.
        """
        return self.combine(OR, [self, other])

    def __invert__(self) -> "Q":
        """
        Negate the condition.
        """
        return self.combine(AND, [self], negated=True)

    def resolve(self, model: type, lookups: Mapping[str, Callable]) -> Any:
        """
        Compile the condition into a SQLAlchemy expression.

        Args:
            model: Model the lookups are resolved against.
            lookups: Registry of available lookups.

        Returns:
            A SQLAlchemy boolean expression.
        """
        clauses = []

        for child in self.children:
            if isinstance(child, Q):
                clauses.append(child.resolve(model, lookups))
            elif isinstance(child, tuple):
                clauses.append(build_condition(model, *child, lookups))
            else:
                clauses.append(child)

        if not clauses:
            return true()

        combined = and_(*clauses) if self.connector == AND else or_(*clauses)

        # Return the final expression
        return not_(combined) if self.negated else combined


@dataclass(frozen=True)
class Page:
    """
    One page of results from `paginate` or `async_paginate`.

    Attributes:
        items: Rows on this page.
        total: Total number of matching rows.
        page: One-based page number.
        per_page: Maximum rows per page.
    """

    items: list[Any]
    total: int
    page: int
    per_page: int

    @property
    def pages(self) -> int:
        """
        Total number of pages, at least one.
        """
        return max(1, math.ceil(self.total / self.per_page))

    @property
    def has_next(self) -> bool:
        """
        Whether a later page exists.
        """
        return self.page < self.pages

    @property
    def has_previous(self) -> bool:
        """
        Whether an earlier page exists.
        """
        return self.page > 1


class QuerySet:
    """
    Immutable, chainable query over a model.

    Subclass it to add reusable query methods, then point
    `Model.queryset_class` at the subclass:

        class EventQuerySet(QuerySet):
            def published(self):
                return self.filter(is_published=True)

    Terminal methods take an optional `session` and fall back to the one the
    queryset is bound to. Plain names need a sync `Session` and `async_` names
    an `AsyncSession`, using the wrong kind raises a clear TypeError. Methods
    that accept lookups or expressions (`get`, `get_or_none`, `aggregate` and
    their async twins) take `session` as a keyword argument instead.

    Attributes:
        model: Model the queryset selects from.
        session: Session bound to the queryset, if any.
        statement: The underlying SQLAlchemy `Select`.
        mode: Result shape: "model", "values", "values_list" or "flat".
        ordered: Whether an explicit ordering was set.
        lookups: Lookup registry, override in subclasses to customise.
    """

    lookups: ClassVar[dict[str, Callable[[Any, Any], Any]]] = LOOKUPS

    def __init__(
        self,
        model: type,
        session: AnySession | None = None,
        statement: Select | None = None,
    ) -> None:
        """
        Create a queryset.

        Args:
            model: Model to select from.
            session: Session used by terminal methods.
            statement: Custom starting statement, `select(model)` by default.
        """
        self.model = model
        self.session = session
        self.statement = select(model) if statement is None else statement
        self.mode = "model"
        self.ordered = False

    def clone(self, **changes: Any) -> "QuerySet":
        """
        Copy the queryset, replacing the given attributes.

        Args:
            **changes: Attributes to override on the copy.

        Returns:
            A new queryset of the same class.
        """
        queryset = copy.copy(self)

        for name, value in changes.items():
            setattr(queryset, name, value)

        return queryset

    def using(self, session: AnySession) -> "QuerySet":
        """
        Bind the queryset to a session.
        """
        return self.clone(session=session)

    def require_session(self, session: AnySession | None = None, asynchronous: bool = False) -> AnySession:
        """
        Return the given session or the bound one, checking its kind.

        Args:
            session: Session to use, the bound one by default.
            asynchronous: Whether an async session is required.

        Returns:
            The session to run the query on.

        Raises:
            RuntimeError: If no session is available.
            TypeError: If the session kind does not match the method used.
        """
        session = session or self.session

        if session is None:
            raise RuntimeError("No session given, pass one or call using(session).")

        # Async sessions have a coroutine execute method
        if iscoroutinefunction(session.execute) != asynchronous:
            if asynchronous:
                raise TypeError(
                    "async_ methods need an AsyncSession, use the sync methods."
                )

            raise TypeError("Sync methods need a Session, use the async_ methods.")

        return session

    def __iter__(self):
        """
        Iterate over the rows using a sync session.
        """
        return iter(self.all())

    async def __aiter__(self):
        """
        Iterate over the rows using an async session.
        """
        for row in await self.async_all():
            yield row

    def __str__(self) -> str:
        """
        Return the SQL text of the query, useful for debugging.
        """
        return str(self.statement)

    def __repr__(self) -> str:
        """
        Show the model and mode.
        """
        return f"<{type(self).__name__} model={self.model.__name__} mode={self.mode}>"

    def __getitem__(self, key: slice) -> "QuerySet":
        """
        Slice the queryset into an OFFSET and LIMIT.

        Args:
            key: A slice such as `[20:40]`.

        Returns:
            A limited queryset.
        """
        if not isinstance(key, slice):
            raise TypeError("QuerySet supports slicing only, use async_first().")

        start = key.start or 0
        queryset = self.offset(start) if start else self

        if key.stop is not None:
            queryset = queryset.limit(key.stop - start)

        return queryset

    # Filtering

    def build_criteria(self, conditions: Iterable[Any], lookups: Mapping[str, Any]) -> list:
        """
        Resolve positional conditions and keyword lookups into expressions.

        Args:
            conditions: `Q` objects or raw SQLAlchemy expressions.
            lookups: Django-style lookups.

        Returns:
            A list of SQLAlchemy expressions.
        """
        criteria = [
            c.resolve(self.model, self.lookups) if isinstance(c, Q) else c
            for c in conditions
        ]
        criteria.extend(
            build_condition(self.model, key, value, self.lookups)
            for key, value in lookups.items()
        )

        return criteria

    def filter(self, *conditions: Any, **lookups: Any) -> "QuerySet":
        """
        Keep rows matching every condition.

        Args:
            *conditions: `Q` objects or raw SQLAlchemy expressions.
            **lookups: Django-style lookups such as `price__gte=10`.

        Returns:
            The filtered queryset.
        """
        criteria = self.build_criteria(conditions, lookups)

        if not criteria:
            return self

        return self.clone(statement=self.statement.where(*criteria))

    def exclude(self, *conditions: Any, **lookups: Any) -> "QuerySet":
        """
        Drop rows matching every condition.

        Args:
            *conditions: `Q` objects or raw SQLAlchemy expressions.
            **lookups: Django-style lookups.

        Returns:
            The filtered queryset.
        """
        criteria = self.build_criteria(conditions, lookups)

        if not criteria:
            return self

        return self.clone(statement=self.statement.where(not_(and_(*criteria))))

    def none(self) -> "QuerySet":
        """
        Return a queryset that matches nothing.
        """
        return self.clone(statement=self.statement.where(false()))

    def search(self, term: str | None, *fields: str) -> "QuerySet":
        """
        Match the term case-insensitively against any of the fields.

        Args:
            term: Text to look for, ignored when empty.
            *fields: Field paths such as "title" or "venue__name".

        Returns:
            The filtered queryset.
        """
        if not term or not fields:
            return self

        # Build quert
        query = Q.combine(OR, [(f"{field}__icontains", term) for field in fields])

        # Return the final filtered queryset
        return self.filter(query)

    def coerce(self, key: str, value: Any) -> Any:
        """
        Convert a raw string value using the field the key refers to.

        Args:
            key: Lookup key such as "price__gte".
            value: Raw value, usually from a query string.

        Returns:
            The converted value, or the original when nothing applies.
        """
        parts = key.split(PATH_SEPARATOR)
        lookup_name = "exact"

        if len(parts) > 1 and parts[-1] in self.lookups:
            lookup_name = parts.pop()

        if lookup_name in INTEGER_LOOKUPS:
            return int(value)

        if lookup_name == "isnull":
            return str(value).strip().lower() not in BooleanField.FALSE_VALUES

        # Resolve the target field
        field = getattr(self.model, "fields", {}).get(parts[0])

        # Only plain columns on this model can be converted
        if len(parts) > 1 or field is None or not field.is_column:
            return value

        if lookup_name in LIST_LOOKUPS:
            items = value if isinstance(value, (list, tuple)) else str(value).split(",")

            return [field.to_python(item) for item in items]

        if lookup_name in CONVERTED_LOOKUPS:
            return field.to_python(value)

        return value

    def is_allowed(self, key: str, allowed: set[str]) -> bool:
        """
        Check a lookup key against an allow-list.

        A key is allowed when it is listed, or when it is a listed name
        followed by a known lookup, e.g. "price__gte" for "price".
        """
        if key in allowed:
            return True

        base, _, suffix = key.rpartition(PATH_SEPARATOR)

        return bool(base) and base in allowed and suffix in self.lookups

    def filter_from(
        self,
        params: Mapping[str, Any],
        allowed: Iterable[str],
        ignore_empty: bool = True,
    ) -> "QuerySet":
        """
        Filter from untrusted parameters such as a request query string.

        Values are converted with each field's `to_python`, so "5" becomes
        5 for an integer field. Conversion errors raise `ValidationError`.

        Args:
            params: Mapping of lookup keys to raw values.
            allowed: Field names or full lookup keys that may be filtered on.
            ignore_empty: Skip empty values instead of filtering on them.

        Returns:
            The filtered queryset.
        """
        permitted = set(allowed)
        lookups: dict[str, Any] = {}

        for key, value in params.items():
            if not self.is_allowed(key, permitted):
                continue

            if ignore_empty and value in EMPTY_VALUES:
                continue

            lookups[key] = self.coerce(key, value)

        return self.filter(**lookups)

    # Shaping

    def order_by(self, *specs: Any) -> "QuerySet":
        """
        Replace the ordering, calling it with no arguments clears it.

        Args:
            *specs: "name", "-name", "?" for random, or SQLAlchemy expressions.

        Returns:
            The ordered queryset.
        """
        clauses = [build_ordering(self.model, spec) for spec in specs]
        statement = self.statement.order_by(None)

        if clauses:
            statement = statement.order_by(*clauses)

        return self.clone(statement=statement, ordered=bool(clauses))

    def limit(self, count: int | None) -> "QuerySet":
        """
        Limit the number of rows.
        """
        return self.clone(statement=self.statement.limit(count))

    def offset(self, count: int | None) -> "QuerySet":
        """
        Skip the given number of rows.
        """
        return self.clone(statement=self.statement.offset(count))

    def distinct(self, *expressions: Any) -> "QuerySet":
        """
        Remove duplicate rows.
        """
        return self.clone(statement=self.statement.distinct(*expressions))

    def join(self, *args: Any, outer: bool = False, **kwargs: Any) -> "QuerySet":
        """
        Join another table, arguments go straight to `Select.join`.

        Args:
            *args: Target and optional ON clause.
            outer: Use a LEFT OUTER JOIN.
            **kwargs: Extra `Select.join` options.
        """
        statement = self.statement.join(*args, isouter=outer, **kwargs)

        return self.clone(statement=statement)

    def group_by(self, *items: Any) -> "QuerySet":
        """
        Group rows, strings are resolved as model attributes.
        """
        clauses = [
            resolve_attribute(self.model, i) if isinstance(i, str) else i for i in items
        ]

        return self.clone(statement=self.statement.group_by(*clauses))

    def having(self, *conditions: Any) -> "QuerySet":
        """
        Filter groups with raw SQLAlchemy expressions.
        """
        return self.clone(statement=self.statement.having(*conditions))

    def options(self, *options: Any) -> "QuerySet":
        """
        Pass raw SQLAlchemy loader or execution options.
        """
        return self.clone(statement=self.statement.options(*options))

    def load(self, strategy: str, *paths: str) -> "QuerySet":
        """
        Apply any `sqlalchemy.orm` loader strategy to relationship paths.

        Args:
            strategy: Loader name such as "selectinload" or "raiseload".
            *paths: Relationship paths, e.g. "venue" or "venue__owner".

        Returns:
            The queryset with loader options applied.
        """
        loaders = [build_loader(self.model, path, strategy) for path in paths]

        return self.options(*loaders)

    def prefetch(self, *paths: str) -> "QuerySet":
        """
        Load relationships with separate SELECT ... IN queries, async safe.
        """
        return self.load("selectinload", *paths)

    def select_related(self, *paths: str) -> "QuerySet":
        """
        Load relationships in the same query with a JOIN.
        """
        return self.load("joinedload", *paths)

    def only(self, *names: str) -> "QuerySet":
        """
        Load only the named columns.
        """
        attributes = [resolve_attribute(self.model, name) for name in names]

        return self.options(orm.load_only(*attributes))

    def defer(self, *names: str) -> "QuerySet":
        """
        Skip loading the named columns until accessed.
        """
        attributes = [resolve_attribute(self.model, name) for name in names]

        return self.options(*(orm.defer(attribute) for attribute in attributes))

    def resolve_columns(self, fields: Iterable[Any], expressions: Mapping[str, Any]) -> list:
        """
        Build the column list for the values methods.

        Args:
            fields: Attribute names or SQLAlchemy columns.
            expressions: Labelled expressions, e.g. `total=func.sum(...)`.

        Returns:
            The columns to select, every column when nothing was given.
        """
        columns = [
            resolve_attribute(self.model, f) if isinstance(f, str) else f
            for f in fields
        ]

        # Extend the columns
        columns.extend(expr.label(name) for name, expr in expressions.items())

        if not columns:
            mapper = inspect(self.model)
            columns = [getattr(self.model, attr.key) for attr in mapper.column_attrs]

        return columns

    def values(self, *fields: Any, **expressions: Any) -> "QuerySet":
        """
        Return dictionaries instead of model instances.

        Args:
            *fields: Attribute names or SQLAlchemy columns.
            **expressions: Labelled expressions such as `total=func.sum(...)`.

        Returns:
            A queryset whose rows are dictionaries.
        """
        columns = self.resolve_columns(fields, expressions)
        statement = self.statement.with_only_columns(
            *columns, maintain_column_froms=True
        )

        return self.clone(statement=statement, mode="values")

    def values_list(self, *fields: Any, flat: bool = False, **expressions: Any) -> "QuerySet":
        """
        Return tuples, or single values with `flat=True`.

        Args:
            *fields: Attribute names or SQLAlchemy columns.
            flat: Return plain values, requires exactly one column.
            **expressions: Labelled expressions.

        Returns:
            A queryset whose rows are tuples or plain values.
        """
        columns = self.resolve_columns(fields, expressions)

        if flat and len(columns) != 1:
            raise ValueError("flat=True requires exactly one column.")

        statement = self.statement.with_only_columns(
            *columns, maintain_column_froms=True
        )

        return self.clone(statement=statement, mode="flat" if flat else "values_list")

    # Custom logic hooks

    def apply(self, function: Callable, *args: Any, **kwargs: Any) -> "QuerySet":
        """
        Run custom logic that receives and returns a queryset or Select.

        Args:
            function: Callable `(queryset, *args, **kwargs)`.
            *args: Extra positional arguments.
            **kwargs: Extra keyword arguments.

        Returns:
            The queryset the function returned, or one wrapping its Select.
        """
        result = function(self, *args, **kwargs)

        if isinstance(result, Select):
            return self.clone(statement=result)

        if result is None:
            raise TypeError("apply() functions must return a QuerySet or Select.")

        return result

    def when(self, condition: Any, function: Callable, otherwise: Callable | None = None) -> "QuerySet":
        """
        Apply a function only when the condition is truthy.

        Args:
            condition: Any value, evaluated for truthiness.
            function: Applied with `apply` when the condition is truthy.
            otherwise: Applied instead when it is falsy.

        Returns:
            The resulting queryset.
        """
        if condition:
            return self.apply(function)

        if otherwise is not None:
            return self.apply(otherwise)

        return self

    # Terminal helpers shared by the sync and async methods

    def unwrap(self, result: Any) -> list[Any]:
        """
        Convert a raw result into the shape selected by `mode`.
        """
        if self.mode == "values":
            return [dict(row) for row in result.mappings().all()]

        if self.mode == "values_list":
            return [tuple(row) for row in result.all()]

        if self.mode == "flat":
            return list(result.scalars().all())

        return list(result.unique().scalars().all())

    def first_queryset(self) -> "QuerySet":
        """
        Return a queryset limited to one row, ordered by primary key if unordered.
        """
        queryset = self

        if self.mode == "model" and not self.ordered:
            queryset = self.order_by("pk")

        return queryset.limit(1)

    def get_queryset(self, conditions: Iterable[Any], lookups: Mapping[str, Any]) -> "QuerySet":
        """
        Return a filtered queryset limited just enough to detect duplicates.
        """
        return self.filter(*conditions, **lookups).limit(GET_LIMIT)

    def pick_one(self, rows: list[Any]) -> Any:
        """
        Return the only row, raising when there are none or several.

        Raises:
            ObjectDoesNotExist: If the list is empty.
            MultipleObjectsReturned: If the list has several rows.
        """
        if not rows:
            raise ObjectDoesNotExist(f"No {self.model.__name__} matches the query.")

        if len(rows) > 1:
            raise MultipleObjectsReturned(
                f"More than one {self.model.__name__} matches the query."
            )

        return rows[0]

    def count_statement(self) -> Select:
        """
        Build a COUNT statement that ignores ordering and slicing.
        """
        subquery = self.statement.order_by(None).limit(None).offset(None).subquery()

        return select(func.count()).select_from(subquery)

    def exists_statement(self) -> Select:
        """
        Build an EXISTS statement for the query.
        """
        return select(self.statement.exists())

    def aggregate_statement(self, expressions: Mapping[str, Any]) -> Select:
        """
        Build a statement computing the labelled aggregate expressions.
        """
        labelled = [expr.label(name) for name, expr in expressions.items()]

        return self.statement.with_only_columns(*labelled).order_by(None)

    def write_statement(self, statement: Any) -> Any:
        """
        Restrict an UPDATE or DELETE to the rows this queryset matches.
        """
        if self.statement.whereclause is not None:
            statement = statement.where(self.statement.whereclause)

        return statement

    def update_statement(self, values: Mapping[str, Any]) -> Any:
        """
        Build an UPDATE statement for the matching rows.
        """
        return self.write_statement(update(self.model).values(**values))

    def delete_statement(self) -> Any:
        """
        Build a DELETE statement for the matching rows.
        """
        return self.write_statement(delete(self.model))

    @staticmethod
    def page_window(page: int, per_page: int) -> tuple[int, int, int]:
        """
        Clamp paging arguments and compute the row offset.

        Args:
            page: Requested one-based page number.
            per_page: Requested rows per page.

        Returns:
            A tuple of (page, per_page, offset).
        """
        page = max(1, page)
        per_page = max(1, per_page)

        return page, per_page, (page - 1) * per_page

    # Sync terminal methods

    def execute(self, session: Session | None = None) -> Any:
        """
        Run the statement and return the raw SQLAlchemy result.
        """
        return self.require_session(session).execute(self.statement)

    def all(self, session: Session | None = None) -> list[Any]:
        """
        Fetch every matching row.

        Args:
            session: Sync session, the bound one by default.

        Returns:
            Model instances, dictionaries or tuples depending on the mode.
        """
        return self.unwrap(self.execute(session))

    def first(self, session: Session | None = None) -> Any | None:
        """
        Fetch the first row, ordered by primary key when unordered.

        Args:
            session: Sync session, the bound one by default.

        Returns:
            The first row, or None when nothing matches.
        """
        rows = self.first_queryset().all(session)

        return rows[0] if rows else None

    def get(self, *conditions: Any, session: Session | None = None, **lookups: Any) -> Any:
        """
        Fetch exactly one row.

        Args:
            *conditions: `Q` objects or raw SQLAlchemy expressions.
            session: Sync session, the bound one by default.
            **lookups: Django-style lookups.

        Returns:
            The single matching row.

        Raises:
            ObjectDoesNotExist: If nothing matches.
            MultipleObjectsReturned: If more than one row matches.
        """
        return self.pick_one(self.get_queryset(conditions, lookups).all(session))

    def get_or_none(self, *conditions: Any, session: Session | None = None, **lookups: Any) -> Any | None:
        """
        Like `get`, but return None when nothing matches.
        """
        try:
            return self.get(*conditions, session=session, **lookups)
        except ObjectDoesNotExist:
            return None

    def count(self, session: Session | None = None) -> int:
        """
        Count the matching rows, ignoring ordering and slicing.
        """
        result = self.require_session(session).execute(self.count_statement())

        return result.scalar_one()

    def exists(self, session: Session | None = None) -> bool:
        """
        Check whether any row matches.
        """
        result = self.require_session(session).execute(self.exists_statement())

        return bool(result.scalar_one())

    def aggregate(self, session: Session | None = None, **expressions: Any) -> dict[str, Any]:
        """
        Compute aggregates over the matching rows.

        Args:
            session: Sync session, the bound one by default.
            **expressions: Labelled expressions, e.g. `total=func.sum(Event.price)`.

        Returns:
            A dictionary of the computed values.
        """
        statement = self.aggregate_statement(expressions)
        result = self.require_session(session).execute(statement)

        return dict(result.mappings().one())

    def paginate(
        self,
        page: int = 1,
        per_page: int = DEFAULT_PER_PAGE,
        session: Session | None = None,
    ) -> Page:
        """
        Fetch one page of results with the total count.

        Args:
            page: One-based page number.
            per_page: Maximum rows per page.
            session: Sync session, the bound one by default.

        Returns:
            A `Page` with the rows and paging details.
        """
        page, per_page, start = self.page_window(page, per_page)
        total = self.count(session)
        items = self[start : start + per_page].all(session)

        return Page(items=items, total=total, page=page, per_page=per_page)

    def create(
        self,
        values: Mapping[str, Any],
        session: Session | None = None,
        validate: bool = True,
        commit: bool = True,
    ) -> Any:
        """
        Create and save a new instance.

        Args:
            values: Attribute values for the new instance.
            session: Sync session, the bound one by default.
            validate: Run the model's `full_clean` first.
            commit: Commit the transaction, otherwise only flush.

        Returns:
            The saved instance.
        """
        instance = self.model(**values)

        # Save and return the saved instance
        return instance.save(self.require_session(session), validate=validate, commit=commit)

    def update(
        self,
        values: Mapping[str, Any],
        session: Session | None = None,
        commit: bool = True,
    ) -> int:
        """
        Update every matching row with a single UPDATE statement.

        Args:
            values: Attribute names mapped to new values or SQL expressions.
            session: Sync session, the bound one by default.
            commit: Commit the transaction, otherwise only flush.

        Returns:
            The number of rows updated.
        """
        return self.run_write(self.update_statement(values), session, commit)

    def delete(self, session: Session | None = None, commit: bool = True) -> int:
        """
        Delete every matching row with a single DELETE statement.

        Args:
            session: Sync session, the bound one by default.
            commit: Commit the transaction, otherwise only flush.

        Returns:
            The number of rows deleted.
        """
        return self.run_write(self.delete_statement(), session, commit)

    def run_write(self, statement: Any, session: Session | None, commit: bool) -> int:
        """
        Execute a write statement and return the affected row count.
        """
        session = self.require_session(session)
        result = session.execute(statement)

        if commit:
            session.commit()

        return result.rowcount

    # Async terminal methods

    async def async_execute(self, session: AsyncSession | None = None) -> Any:
        """
        Run the statement and return the raw SQLAlchemy result.
        """
        session = self.require_session(session, asynchronous=True)

        return await session.execute(self.statement)

    async def async_all(self, session: AsyncSession | None = None) -> list[Any]:
        """
        Fetch every matching row.

        Args:
            session: Async session, the bound one by default.

        Returns:
            Model instances, dictionaries or tuples depending on the mode.
        """
        return self.unwrap(await self.async_execute(session))

    async def async_first(self, session: AsyncSession | None = None) -> Any | None:
        """
        Fetch the first row, ordered by primary key when unordered.

        Args:
            session: Async session, the bound one by default.

        Returns:
            The first row, or None when nothing matches.
        """
        rows = await self.first_queryset().async_all(session)

        return rows[0] if rows else None

    async def async_get(self, *conditions: Any, session: AsyncSession | None = None, **lookups: Any) -> Any:
        """
        Fetch exactly one row.

        Args:
            *conditions: `Q` objects or raw SQLAlchemy expressions.
            session: Async session, the bound one by default.
            **lookups: Django-style lookups.

        Returns:
            The single matching row.

        Raises:
            ObjectDoesNotExist: If nothing matches.
            MultipleObjectsReturned: If more than one row matches.
        """
        rows = await self.get_queryset(conditions, lookups).async_all(session)

        return self.pick_one(rows)

    async def async_get_or_none(self, *conditions: Any, session: AsyncSession | None = None, **lookups: Any) -> Any | None:
        """
        Like `async_get`, but return None when nothing matches.
        """
        try:
            return await self.async_get(*conditions, session=session, **lookups)
        except ObjectDoesNotExist:
            return None

    async def async_count(self, session: AsyncSession | None = None) -> int:
        """
        Count the matching rows, ignoring ordering and slicing.
        """
        session = self.require_session(session, asynchronous=True)
        result = await session.execute(self.count_statement())

        return result.scalar_one()

    async def async_exists(self, session: AsyncSession | None = None) -> bool:
        """
        Check whether any row matches.
        """
        session = self.require_session(session, asynchronous=True)
        result = await session.execute(self.exists_statement())

        return bool(result.scalar_one())

    async def async_aggregate(self, session: AsyncSession | None = None, **expressions: Any) -> dict[str, Any]:
        """
        Compute aggregates over the matching rows.

        Args:
            session: Async session, the bound one by default.
            **expressions: Labelled expressions, e.g. `total=func.sum(Event.price)`.

        Returns:
            A dictionary of the computed values.
        """
        session = self.require_session(session, asynchronous=True)
        result = await session.execute(self.aggregate_statement(expressions))

        return dict(result.mappings().one())

    async def async_paginate(
        self,
        page: int = 1,
        per_page: int = DEFAULT_PER_PAGE,
        session: AsyncSession | None = None,
    ) -> Page:
        """
        Fetch one page of results with the total count.

        Args:
            page: One-based page number.
            per_page: Maximum rows per page.
            session: Async session, the bound one by default.

        Returns:
            A `Page` with the rows and paging details.
        """
        page, per_page, start = self.page_window(page, per_page)
        total = await self.async_count(session)
        items = await self[start : start + per_page].async_all(session)

        return Page(items=items, total=total, page=page, per_page=per_page)

    async def async_create(
        self,
        values: Mapping[str, Any],
        session: AsyncSession | None = None,
        validate: bool = True,
        commit: bool = True,
    ) -> Any:
        """
        Create and save a new instance.

        Args:
            values: Attribute values for the new instance.
            session: Async session, the bound one by default.
            validate: Run the model's `full_clean` first.
            commit: Commit the transaction, otherwise only flush.

        Returns:
            The saved instance.
        """
        instance = self.model(**values)
        session = self.require_session(session, asynchronous=True)

        # # Save and return the saved instance
        return await instance.async_save(session, validate=validate, commit=commit)

    async def async_update(
        self,
        values: Mapping[str, Any],
        session: AsyncSession | None = None,
        commit: bool = True,
    ) -> int:
        """
        Update every matching row with a single UPDATE statement.

        Args:
            values: Attribute names mapped to new values or SQL expressions.
            session: Async session, the bound one by default.
            commit: Commit the transaction, otherwise only flush.

        Returns:
            The number of rows updated.
        """
        statement = self.update_statement(values)

        return await self.async_run_write(statement, session, commit)

    async def async_delete(self, session: AsyncSession | None = None, commit: bool = True) -> int:
        """
        Delete every matching row with a single DELETE statement.

        Args:
            session: Async session, the bound one by default.
            commit: Commit the transaction, otherwise only flush.

        Returns:
            The number of rows deleted.
        """
        return await self.async_run_write(self.delete_statement(), session, commit)

    async def async_run_write(self, statement: Any, session: AsyncSession | None, commit: bool) -> int:
        """
        Execute a write statement and return the affected row count.
        """
        session = self.require_session(session, asynchronous=True)
        result = await session.execute(statement)

        if commit:
            await session.commit()

        return result.rowcount
