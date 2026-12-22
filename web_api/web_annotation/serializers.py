from typing import ClassVar, cast

from rest_framework import serializers

from .models import AlleleQuery, Job, User


class JobSerializer(serializers.ModelSerializer):
    """Job model serializer class."""
    owner = serializers.ReadOnlyField(source="owner.email")

    class Meta:  # pylint: disable=too-few-public-methods
        """Meta class for job serializer."""
        model = Job
        fields: ClassVar = [
            "id", "name", "created", "status", "duration", "owner", "error"]

    def to_representation(self, instance: Job) -> dict:
        """Transform status into human-readable format."""
        representation = cast(dict, super().to_representation(instance))
        representation["status"] = Job.Status(instance.status).name.lower()
        return representation


class UserSerializer(serializers.ModelSerializer):
    """User model serializer class."""
    jobs = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Job.objects.all())

    class Meta:  # pylint: disable=too-few-public-methods
        """Meta class for user serializer."""
        model = User
        fields: ClassVar = ["email", "jobs"]


class _ClientTextField(serializers.CharField):
    """A required text that can be empty and keeps its whitespace."""

    def __init__(self, *, max_length: int) -> None:
        super().__init__(
            max_length=max_length, allow_blank=True, trim_whitespace=False)


class ClientErrorSerializer(serializers.Serializer):
    """The report of one unhandled error in the web UI.

    The caps keep a whole report under the 10,000 characters of a Zulip
    message.
    """
    # The view only validates a report, so ``create`` and ``update`` stay
    # abstract.
    # pylint: disable=abstract-method

    MAX_STACK_LENGTH = 5120

    name = _ClientTextField(max_length=128)
    message = _ClientTextField(max_length=1024)
    stack = _ClientTextField(max_length=MAX_STACK_LENGTH)
    url = _ClientTextField(max_length=2048)
    userAgent = _ClientTextField(max_length=512)

    def validate(self, attrs: dict[str, str]) -> dict[str, str]:
        """Refuse a report with a field that the serializer does not know."""
        if set(self.initial_data) - set(self.fields):
            raise serializers.ValidationError("unknown field")
        return attrs


class AlleleSerializer(serializers.ModelSerializer):
    """Allele model serializer class."""
    owner = serializers.ReadOnlyField(source="owner.email")

    class Meta:  # pylint: disable=too-few-public-methods
        """Meta class for job serializer."""
        model = AlleleQuery
        fields: ClassVar = ["id", "allele", "owner", "note", "last_used"]
