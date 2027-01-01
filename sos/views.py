from django.conf import settings
from django.db.models import Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from accounts.models import User
from config.throttles import FirstAidThrottle, SOSRaiseThrottle

from .models import Incident
from .serializers import IncidentSerializer, RaiseSOSSerializer
from .services import (SOSActionError, accept_incident, decline_incident, raise_sos,
                       resolve_incident)


class IncidentViewSet(viewsets.ReadOnlyModelViewSet):
    """
    GET  /api/incidents/               incidents I raised or was alerted about
    GET  /api/incidents/<id>/          one incident with its alerts
    POST /api/incidents/raise/         the SOS button
    POST /api/incidents/<id>/accept/   I'm going to help
    POST /api/incidents/<id>/decline/  I can't help
    POST /api/incidents/<id>/resolve/  help given, incident over
    """
    serializer_class = IncidentSerializer

    def get_queryset(self):
        user = self.request.user
        qs = (Incident.objects
              .select_related("resident", "flat__tower", "society", "assigned_responder")
              .prefetch_related("alerts__recipient")
              .filter(is_sample=False))  # sandbox sample history is for analytics only
        if user.is_staff:
            return qs
        visible = Q(resident=user) | Q(alerts__recipient=user)
        residency = getattr(user, "residency", None)
        if user.role in (User.Role.SECURITY, User.Role.MANAGER) and residency:
            visible |= Q(society_id=residency.society_id)  # guards/managers see their society
        return qs.filter(visible).distinct()

    @action(detail=False, methods=["post"], url_path="raise",
            serializer_class=RaiseSOSSerializer,
            throttle_classes=[SOSRaiseThrottle])  # only active in DEMO_MODE
    def raise_(self, request):
        data = RaiseSOSSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        incident = raise_sos(request.user, **data.validated_data)
        return Response(IncidentSerializer(incident).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"], url_path="voice",
            parser_classes=[MultiPartParser, FormParser],
            throttle_classes=[SOSRaiseThrottle])
    def voice(self, request):
        """POST /api/incidents/voice/  multipart: audio (required), category, latitude,
        longitude. Alerts go out immediately; the recording is transcribed afterwards."""
        from .voice import ALLOWED_TYPES

        audio = request.FILES.get("audio")
        if audio is None:
            return Response({"detail": "Send the recording as the 'audio' file."},
                            status=status.HTTP_400_BAD_REQUEST)
        if audio.size > settings.VOICE_MAX_BYTES:
            return Response({"detail": "Recording too long (max about 60 seconds)."},
                            status=status.HTTP_400_BAD_REQUEST)
        ctype = (audio.content_type or "").split(";")[0].strip().lower()
        if ctype and ctype not in ALLOWED_TYPES:
            return Response({"detail": f"Unsupported audio type: {ctype}"},
                            status=status.HTTP_400_BAD_REQUEST)
        fields = RaiseSOSSerializer(data={k: request.data.get(k) for k in
                                          ("category", "latitude", "longitude")
                                          if request.data.get(k) not in (None, "")})
        fields.is_valid(raise_exception=True)
        incident = raise_sos(request.user, **fields.validated_data,
                             voice_audio=(audio.name or "sos.webm", audio.read()))
        return Response(IncidentSerializer(incident).data, status=status.HTTP_201_CREATED)

    def _run(self, func, request):
        try:
            incident = func(self.get_object(), request.user)
        except SOSActionError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        incident.refresh_from_db()
        return Response(IncidentSerializer(incident).data)

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        return self._run(accept_incident, request)

    @action(detail=True, methods=["post"])
    def decline(self, request, pk=None):
        return self._run(decline_incident, request)

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        return self._run(resolve_incident, request)

    @action(detail=True, methods=["get"], url_path="first-aid",
            throttle_classes=[FirstAidThrottle, UserRateThrottle])
    def first_aid(self, request, pk=None):
        """GET /api/incidents/<id>/first-aid/  - RAG first-aid steps for this incident.
        Uses the resident's original message (query rewriting translates it to English).
        Only an empty one-tap SOS falls back to the triage summary or the category."""
        from firstaid.assistant import answer

        incident = self.get_object()
        query = incident.message or incident.guardian_summary or incident.category
        return Response({"incident": incident.pk, "query": query,
                         **answer(query, is_sos=True)})
