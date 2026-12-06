"""Shared DynamoDB resource and client helpers."""

import os
from functools import lru_cache
from typing import Any

import boto3
from boto3.dynamodb.types import TypeSerializer

_SERIALIZER = TypeSerializer()


def serialize_item(item: dict[str, Any]) -> dict[str, Any]:
    """Convert a Python dict to a low-level DynamoDB AttributeValue map."""
    return {k: _SERIALIZER.serialize(v) for k, v in item.items()}


@lru_cache(maxsize=1)
def get_dynamodb_resource():
    """Return a cached boto3 DynamoDB resource."""
    return boto3.resource("dynamodb")


@lru_cache(maxsize=1)
def get_dynamodb_client():
    """Return a cached boto3 DynamoDB client."""
    return boto3.client("dynamodb")


@lru_cache(maxsize=1)
def get_sqs_client():
    """Return a cached boto3 SQS client."""
    return boto3.client("sqs")


@lru_cache(maxsize=1)
def get_ses_client():
    """Return a cached boto3 SES client."""
    return boto3.client("ses")


def get_events_table():
    """Return the Events DynamoDB Table resource."""
    return get_dynamodb_resource().Table(os.environ["EVENTS_TABLE"])


def get_categories_table():
    """Return the TicketCategories DynamoDB Table resource."""
    return get_dynamodb_resource().Table(os.environ["TICKET_CATEGORIES_TABLE"])


def get_orders_table():
    """Return the Orders DynamoDB Table resource."""
    return get_dynamodb_resource().Table(os.environ["ORDERS_TABLE"])
