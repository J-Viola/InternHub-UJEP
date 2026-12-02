import logging
import random
from datetime import date, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from notifications.services import EmailService, NotificationService
from rest_framework import generics, serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from api.views import StandardResultsSetPagination
from practices.models import Practice
from student_practices.external_evaluation import (
    ALREADY_EVALUATED_DETAIL,
    ExternalEvaluationError,
    external_evaluator_contact,
    resolve_external_evaluation,
)
from student_practices.locking import lock_document, lock_student_practice, retry_on_deadlock
from student_practices.messages import StudentPracticeMessages
from student_practices.models import (
    DocumentHelper,
    DocumentStatus,
    DocumentType,
    EmployerInvitation,
    Evaluation,
    StudentPractice,
    StudentPracticeWorkflowState,
    UploadedDocument,
)
from student_practices.permissions import (
    CanAccessEvaluation,
    CanConfirmContract,
    HasDocumentAccess,
    IsGarantForStudentPractice,
    IsOrganizationApproverForStudentPractice,
    IsSubjectTeacherOrHeadForPractice,
)
from student_practices.services import (
    DOCUMENT_REVIEW_BLOCKED_DETAILS,
    ContractDocumentNotApprovedError,
    StudentPracticeService,
)
from users.action_log import ActionLogService
from users.constants import ActionLogType
from users.models import ActionLog, InvalidStagTicketError, OrganizationUser, StudentUser
from users.permissions import (
    CanCancelStudentPractice,
    IsAdminUser,
    IsGarantPraxe,
    IsNotCancelled,
    IsOrganizationOwner,
    IsStagStudent,
    IsStagTeacher,
    IsStudentOwner,
    IsStudentPracticeAccessible,
)
from users.stag_ticket import ticket_from_token

from .serializers import (
    ActionLogSerializer,
    CancelStudentPracticeSerializer,
    CreateInvitationSerializer,
    EmployerInvitationApprovalSerializer,
    EmployerInvitationSerializer,
    EvaluationSerializer,
    ExternalEvaluationDataSerializer,
    ExternalEvaluationSubmitSerializer,
    ListStudentPracticeSerializer,
    StudentPracticeCardSerializer,
    TransitionStudentPracticeSerializer,
)

logger = logging.getLogger(__name__)


# R-04/WP-14: čekající oprava dokumentu = praxe ve stavu „Čeká na schválení
# dokumentů“ / „Ukončeno“ s některým připojeným dokumentem ve stavu PENDING
# (doklad čeká na kontrolu garanta). Používá se v seznamech „Nevyřízené“.
PENDING_REPAIR_STATES = (
    StudentPracticeWorkflowState.AWAITING_DOCUMENTS,
    StudentPracticeWorkflowState.ENDED,
)


def _pending_repair_q():
    """Q pro praxi s čekající opravou dokumentu (PENDING contract/content/feedback)."""
    return Q(workflow_state__in=PENDING_REPAIR_STATES) & (
        Q(contract_document__status=DocumentStatus.PENDING)
        | Q(content_document__status=DocumentStatus.PENDING)
        | Q(feedback_document__status=DocumentStatus.PENDING)
    )


@extend_schema(tags=["Employer Invitations"])
class EmployerInvitationViewSet(ModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = EmployerInvitationSerializer

    def get_permissions(self):
        if self.action in ["create", "update", "partial_update", "destroy"]:
            return [IsAuthenticated(), IsOrganizationOwner()]
        return [IsAuthenticated()]

    def get_queryset(self):
        user = self.request.user
        qs = EmployerInvitation.objects.select_related("user", "employer", "practice", "practice__subject__department")
        if user.is_superuser:
            return qs
        if hasattr(user, "employer_profile") and user.employer_profile:
            return qs.filter(practice__employer=user.employer_profile)
        return EmployerInvitation.objects.none()

    @extend_schema(summary="List all employer invitations")
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(summary="Create an employer invitation")
    def create(self, request, *args, **kwargs):
        response = super().create(request, *args, **kwargs)

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.CREATE,
            object_type="EmployerInvitation",
            description=f"Vytvoření pozvánky zaměstnavatelem (aktér #{request.user.pk})",
        )
        return response

    @extend_schema(summary="Get employer invitation detail")
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @extend_schema(summary="Update an employer invitation")
    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        response = super().update(request, *args, **kwargs)

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.UPDATE,
            object_type="EmployerInvitation",
            object_id=instance.invitation_id,
            description=f"Úprava pozvánky ID {instance.invitation_id}",
        )
        return response

    @extend_schema(summary="Partial update an employer invitation")
    def partial_update(self, request, *args, **kwargs):
        return super().partial_update(request, *args, **kwargs)

    @extend_schema(summary="Delete an employer invitation")
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.DELETE,
            object_type="EmployerInvitation",
            object_id=instance.invitation_id,
            description=f"Smazání pozvánky ID {instance.invitation_id}",
        )
        return super().destroy(request, *args, **kwargs)


class CreateInvitationView(APIView):
    permission_classes = [IsAuthenticated, IsOrganizationOwner]

    @extend_schema(
        summary="Create employer invitations for students",
        description="Creates pending invitations for specified students to a specific practice. **Permissions: Organization Owner**",
        tags=["Student Practices"],
        request=CreateInvitationSerializer,
        responses={201: OpenApiResponse(description="Invitations created successfully")},
    )
    def post(self, request):
        serializer = CreateInvitationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        practice_id = serializer.validated_data["practice_id"]
        student_ids = serializer.validated_data["student_ids"]

        try:
            result = StudentPracticeService.create_invitations(request.user, practice_id, student_ids)
            return Response(result, status=status.HTTP_201_CREATED)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class EmployerInvitationApprovalView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Approve or reject an employer invitation",
        description="Processes a student's response to an employer invitation (ACCEPT/REJECT). **Permissions: Authenticated Student**",
        tags=["Student Practices"],
        request=EmployerInvitationApprovalSerializer,
        responses={200: OpenApiResponse(description="Invitation processed")},
    )
    def post(self, request):
        """
        Schválí nebo zamítne employer_invitation a případně vytvoří StudentPractice záznam
        """
        serializer = EmployerInvitationApprovalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        invitation_id = serializer.validated_data["invitation_id"]
        action = serializer.validated_data["action"]

        result = StudentPracticeService.process_invitation_approval(request.user, invitation_id, action)
        return Response(result, status=status.HTTP_200_OK)


@extend_schema_view(
    get=extend_schema(
        summary="List pending student practices (Admin)",
        description=(
            "Returns student practices awaiting a decision — `workflow_state` APPLIED or "
            "AWAITING_CONTENT_APPROVAL, plus AWAITING_DOCUMENTS/ENDED with a PENDING document "
            "(čekající oprava dokumentu; not `approval_status`). **Permissions: Admin/Staff or teacher/garant**"
        ),
        tags=["Student Practices - Admin"],
    )
)
class AdminPracticeListView(generics.ListAPIView):
    """
    Lists pending student practice applications.

    Tightened permissions from IsAuthenticated to
    IsStagTeacher | IsGarantPraxe | IsAdminUser, and added department-scoped
    filtering so teachers/garents only see applications from their own department.
    """

    permission_classes = [IsAuthenticated, IsStagTeacher | IsGarantPraxe | IsAdminUser]
    serializer_class = ListStudentPracticeSerializer
    queryset = StudentPractice.objects.all()

    def get_queryset(self):
        user = self.request.user
        # A-L2-04/A-L4-01: „Nevyřízené“ = akční stavy workflow, ne approval_status
        # (ten zůstává PENDING až do CONTRACTED, takže vyřízené řádky nemizely).
        # R-04/WP-14: navíc čekající oprava dokumentu — AWAITING_DOCUMENTS/ENDED
        # s dokumentem PENDING musí zůstat vidět jako „čeká na kontrolu“.
        qs = (
            StudentPractice.objects.filter(
                Q(
                    workflow_state__in=[
                        StudentPracticeWorkflowState.APPLIED,
                        StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL,
                    ]
                )
                | _pending_repair_q(),
                is_cancelled=False,
            )
            .select_related(
                "user",
                "practice__subject__department",
                "practice__employer",
                "contract_document",
                "content_document",
                "feedback_document",
            )
            .distinct()
            .order_by("student_practice_id")
        )

        # Non-admin professors see only applications from their own department
        from users.models import ProfessorUser

        if not user.is_superuser and isinstance(user, ProfessorUser):
            from users.services import get_user_department_ids

            dept_ids = get_user_department_ids(user)
            if dept_ids:
                qs = qs.filter(practice__subject__department_id__in=dept_ids)

        return qs


class ProfessorApplicationsView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ListStudentPracticeSerializer
    pagination_class = StandardResultsSetPagination

    @extend_schema(
        summary="Get pending applications for professor",
        description=(
            "Returns student applications awaiting a decision that the logged-in professor "
            "is authorized to approve — `workflow_state` APPLIED or AWAITING_CONTENT_APPROVAL, "
            "plus AWAITING_DOCUMENTS/ENDED with a PENDING document (čekající oprava dokumentu) "
            "(as department head, subject manager, or teacher). "
            "**Permissions: Professor User**"
        ),
        tags=["Student Practices"],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        from django.db.models import Q

        from users.models import DepartmentRole, ProfessorUser, UserSubjectType

        user = self.request.user
        if not isinstance(user, ProfessorUser):
            return StudentPractice.objects.none()

        # Build filter for applications the professor can approve
        # 1. As department head
        filters = Q()
        if user.department_role == DepartmentRole.HEAD and user.department:
            filters |= Q(practice__subject__department=user.department)

        # 2. As subject manager
        filters |= Q(practice__subject__subject_manager=user)

        # 3. As subject teacher
        subject_ids = user.user_subjects.filter(role=UserSubjectType.Professor).values_list("subject_id", flat=True)
        filters |= Q(practice__subject_id__in=subject_ids)

        return (
            StudentPractice.objects.filter(filters)
            .filter(
                Q(
                    workflow_state__in=[
                        StudentPracticeWorkflowState.APPLIED,
                        StudentPracticeWorkflowState.AWAITING_CONTENT_APPROVAL,
                    ]
                )
                # R-04/WP-14: čekající oprava dokumentu (PENDING) zůstává vidět
                # v „Nevyřízených“ i ve stavu AWAITING_DOCUMENTS/ENDED.
                | _pending_repair_q(),
                is_cancelled=False,
            )
            .select_related(
                "user",
                "practice__subject__department",
                "practice__employer",
                "contract_document",
                "content_document",
                "feedback_document",
            )
            .distinct()
            .order_by("student_practice_id")
        )


class StudentPracticeListView(generics.ListAPIView):
    @extend_schema(
        summary="List student practices by practice ID",
        description=(
            "Returns all student practices (applications) for a specific practice. "
            "Organization users only see applications for their own practice. "
            "**Permissions: Stag teacher, garant, admin, or organization owner of the practice**"
        ),
        tags=["Student Practices"],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    # A-L3-04: organizace se přes `/praxe` → „Zobrazit přihlášky“ → karta praxe
    # potřebuje tento endpoint; role se proto ověřuje v get_queryset, kde je
    # známá i konkrétní praxe (organizace jen vlastní nabídka).
    permission_classes = [IsAuthenticated]
    serializer_class = ListStudentPracticeSerializer
    pagination_class = StandardResultsSetPagination

    def _has_school_role(self, user) -> bool:
        """Stejné rolové pravidlo jako dřívější class-level permission."""
        return (
            IsStagTeacher().has_permission(self.request, self)
            or IsGarantPraxe().has_permission(self.request, self)
            or IsAdminUser().has_permission(self.request, self)
        )

    def get_queryset(self):
        # Tohle má být probíhajících praxí po prokliknutí na specifickou praxi
        user = self.request.user
        practice_id = self.kwargs.get("practice_id")

        if not practice_id:
            raise ValidationError({"error": "practice_id is required"})

        practice = Practice.objects.filter(practice_id=practice_id).first()
        if not practice:
            raise NotFound({"error": "Practice not found"})

        # A-L3-04: organizace smí jen vlastní nabídku (stejné pravidlo jako
        # IsStudentPracticeAccessible), pro cizí praxi 403 bez úniku dat.
        # Superuser (admin) je vyhodnocen první — nemá vazbu na organizaci.
        if user.is_superuser:
            pass
        elif isinstance(user, OrganizationUser):
            employer_profile = getattr(user, "employer_profile", None)
            if employer_profile is None or practice.employer_id != employer_profile.pk:
                raise PermissionDenied("K této praxi nemáte přístup.")
        elif not self._has_school_role(user):
            raise PermissionDenied("K této akci nemáte oprávnění.")

        # Filter student practices by practice_id with select_related for optimization
        qs = (
            StudentPractice.objects.filter(practice=practice)
            .select_related(
                "user",
                "practice__subject__department",
                "practice__employer",
            )
            .all()
        )

        # Department scope for non-admin professors
        from users.models import ProfessorUser

        if not user.is_superuser and isinstance(user, ProfessorUser):
            from users.services import get_user_department_ids

            dept_ids = get_user_department_ids(user)
            if dept_ids:
                qs = qs.filter(practice__subject__department_id__in=dept_ids)

        return qs


class OrganizationApplicationsView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ListStudentPracticeSerializer
    pagination_class = StandardResultsSetPagination

    @extend_schema(
        summary="Get pending applications for organization",
        description=(
            "Returns student applications for the practices belonging to the logged-in organization "
            "that wait for its decision — `workflow_state` PRELIMINARY_APPROVED. "
            "**Permissions: Organization User**"
        ),
        tags=["Student Practices"],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        user = self.request.user
        # Zjisti employer_profile id z přihlášeného uživatele (OrganizationUser)
        employer_profile = getattr(user, "employer_profile", None)
        if not employer_profile:
            return StudentPractice.objects.none()

        # A-L2-04: organizace řeší jen přihlášky čekající na její rozhodnutí.
        return StudentPractice.objects.filter(
            practice__employer=employer_profile,
            workflow_state=StudentPracticeWorkflowState.PRELIMINARY_APPROVED,
            is_cancelled=False,
        ).select_related(
            "user",
            "practice__subject__department",
            "practice__employer",
        )


class StudentPracticeUploadDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = UploadedDocument
        fields = ("document",)

    def validate_document(self, uploaded_file):
        ext = uploaded_file.name.rsplit(".", 1)[-1].lower()
        allowed_exts = ("doc", "docx", "pdf", "xlsx")
        if ext not in allowed_exts:
            raise serializers.ValidationError(StudentPracticeMessages.INVALID_EXTENSION)

        # Sdílený validátor velikosti (backend/api/validators.py — SystemSettings.max_upload_size)
        from django.core.exceptions import ValidationError as DjangoValidationError

        from api.validators import validate_file_size

        try:
            validate_file_size(uploaded_file)
        except DjangoValidationError as e:
            raise serializers.ValidationError("; ".join(e.messages))

        if ext == "docx":
            import zipfile

            try:
                uploaded_file.seek(0)
                with zipfile.ZipFile(uploaded_file) as zf:
                    names = zf.namelist()
                    if "[Content_Types].xml" not in names:
                        raise serializers.ValidationError("Invalid .docx file structure.")
                uploaded_file.seek(0)
            except zipfile.BadZipFile:
                raise serializers.ValidationError("File is not a valid .docx archive.")

        allowed_mimes = {
            "application/msword",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
        content_type = getattr(uploaded_file, "content_type", "")
        if content_type and content_type not in allowed_mimes:
            raise serializers.ValidationError(f"Invalid MIME type: {content_type}")

        return uploaded_file

    def update(self, instance, validated_data):
        if instance.document:
            instance.document.delete(save=False)

        file = validated_data["document"]
        sp = getattr(instance, "student_practice", None)
        user_id = getattr(getattr(sp, "user", None), "user_id", None) or random.randint(0, 99999999)
        file.name = DocumentHelper.create_name_for_document(instance.document_type, user_id, file.name)
        instance.document = file
        instance.uploaded_at = timezone.now()  # Use timezone.now()
        instance.save()
        return instance


class DocumentReviewSerializer(serializers.ModelSerializer):
    class Meta:
        model = UploadedDocument
        fields = ("status", "review_note")


class DocumentReviewView(APIView):
    permission_classes = [
        IsAuthenticated,
        IsSubjectTeacherOrHeadForPractice | IsAdminUser,
    ]

    @extend_schema(
        summary="Review a document",
        description="Allows a professor or admin to approve or reject a document with a note. "
        "**Permissions: Subject Teacher, Head, or Admin**",
        tags=["Documents"],
        request=DocumentReviewSerializer,
        responses={200: DocumentReviewSerializer},
    )
    def patch(self, request, document_id):
        try:
            status_val = request.data.get("status")
            review_note = request.data.get("review_note", "")

            if status_val is None:
                raise ValueError("Status is required")

            # Verify document exists (get_object_or_404 raises 404 if missing)
            get_object_or_404(UploadedDocument, document_id=document_id)

            document, blocked_reason = StudentPracticeService.process_document_review(
                user=request.user,
                document_id=document_id,
                status_val=int(status_val),
                review_note=review_note,
            )
            serializer = DocumentReviewSerializer(document)
            data = dict(serializer.data)
            if blocked_reason:
                data["blocked_reason"] = blocked_reason
                data["detail"] = DOCUMENT_REVIEW_BLOCKED_DETAILS.get(
                    blocked_reason,
                    "Smlouva byla schválena, ale praxe nepostoupila.",
                )
            return Response(data, status=status.HTTP_200_OK)
        except PermissionDenied:
            raise  # Let DRF return 403, not 500
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("Chyba při recenzi dokumentu")
            raise


class StudentPracticeUploadDocumentView(APIView):
    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAuthenticated, HasDocumentAccess]

    @extend_schema(
        summary="Upload a document for a student practice",
        description=(
            "Uploads a file and attaches it to the specified StudentPractice record. "
            "**Permissions: Student (Owner) or Authorized Personnel**"
        ),
        tags=["Documents"],
        parameters=[
            OpenApiParameter(
                name="document_id",
                location=OpenApiParameter.PATH,
                type=int,
                description="ID of the student practice",
            ),
        ],
        request=StudentPracticeUploadDocumentSerializer,
        responses={
            201: OpenApiResponse(description="Document successfully uploaded"),
            400: OpenApiResponse(description="Bad request"),
            403: OpenApiResponse(description="Permission denied"),
            404: OpenApiResponse(description="StudentPractice not found"),
        },
    )
    @retry_on_deadlock
    @transaction.atomic
    def post(self, request, document_id):
        import os

        get_object_or_404(UploadedDocument.objects.only("pk"), pk=document_id)
        document, sp = lock_document(document_id)
        self.check_object_permissions(request, document)

        file_obj = request.FILES.get("document") or request.FILES.get("file")
        if file_obj:
            # Max velikost souboru dle SystemSettings.max_upload_size (sdílený validátor
            # z backend/api/validators.py — sjednocení duplicitního limitu).
            from django.core.exceptions import ValidationError as DjangoValidationError

            from api.validators import validate_file_size

            try:
                validate_file_size(file_obj)
            except DjangoValidationError as e:
                return Response(
                    {"detail": "; ".join(e.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Extension and MIME validation
            ext = os.path.splitext(file_obj.name)[1].lower()
            if ext not in [".pdf", ".docx", ".doc", ".xlsx"]:
                return Response(
                    {"detail": "Nepodporovaný formát souboru. Povolené formáty: PDF, DOCX, XLSX."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if ext in (".pdf", ".docx"):
                from api.validators import validate_file_content

                try:
                    validate_file_content(file_obj)
                except DjangoValidationError as e:
                    return Response({"detail": "; ".join(e.messages)}, status=status.HTTP_400_BAD_REQUEST)

            # Filename sanitization against path traversal
            safe_name = os.path.basename(file_obj.name).replace("..", "").replace("/", "").replace("\\", "")
            file_obj.name = safe_name

            # late_submission flag: lhůta dokumentace běží od ukončení praxe
            # (practice.end_date) a platí v jakémkoli stavu přihlášky.
            if sp:
                from student_practices.services import is_late_submission

                if is_late_submission(sp):
                    document.late_submission = True

        serializer = StudentPracticeUploadDocumentSerializer(document, data=request.data, partial=True)
        previous_status = document.status
        was_rejected = previous_status == DocumentStatus.REJECTED
        serializer.is_valid(raise_exception=True)
        serializer.save()
        # R-04: nový obsah musí znovu projít review. Zamítnutý dokument ale
        # zůstává REJECTED až do opravy vlastníkem — jinak by jej neoprávněný
        # uploadér „vyčistil" a stav DOCUMENTS_REJECTED by lhal. Reset řeší
        # služba u vlastníka (spolu s návratem do stavu před zamítnutím).
        if not was_rejected and document.status != DocumentStatus.PENDING:
            document.status = DocumentStatus.PENDING
            document.review_note = ""
            document.save(update_fields=["status", "review_note"])

        transaction.on_commit(lambda: EmailService.notify_professors_document_upload(document))
        # A-L3-03: vedle e-mailu i in-app notifikace garantovi (e-mail zůstává jeden).
        transaction.on_commit(lambda: NotificationService.notify_garant_document_uploaded(document))

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.DOCUMENT_UPLOAD,
            object_type="UploadedDocument",
            object_id=document.pk,
            description=f"Nahrání dokumentu {document.document_type} (ID: {document.pk}) aktérem #{request.user.pk}",
        )

        # po nahrání smluvního dokumentu (CONTRACT) ze stavu
        # AWAITING_CONTRACT automatický přechod do AWAITING_DOCUMENTS (atomicky + ActionLog).
        if sp and document.document_type == DocumentType.CONTRACT:
            StudentPracticeService.transition_to_awaiting_documents_after_contract_upload(sp, request.user)
        # R-04: nahrazení zamítnutých dokumentů (ze DOCUMENTS_REJECTED) vrací
        # praxi do ENDED (závěrečné) / AWAITING_DOCUMENTS (smluvní);
        # upload nikdy neschvaluje — doklad zůstává PENDING.
        if sp and was_rejected:
            StudentPracticeService.mark_documents_repair_uploaded(sp, request.user, document, was_rejected)

        return Response(
            {"detail": StudentPracticeMessages.DOCUMENT_UPLOAD_SUCCESS},
            status=status.HTTP_201_CREATED,
        )


class StudentPracticeDownloadDocumentView(APIView):
    permission_classes = [IsAuthenticated, HasDocumentAccess]

    @extend_schema(
        summary="Download a document",
        description="Streams the file associated with the given UploadedDocument ID. **Permissions: Owner or Authorized Personnel**",
        tags=["Documents"],
        parameters=[
            OpenApiParameter(
                name="document_id",
                location=OpenApiParameter.PATH,
                type=int,
                description="ID of the uploaded document",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=OpenApiTypes.BINARY,
                description="Binary stream of the requested file",
            ),
            403: OpenApiResponse(description="Permission denied"),
            404: OpenApiResponse(description="UploadedDocument not found"),
        },
    )
    def get(self, request, document_id):
        document = get_object_or_404(UploadedDocument, pk=document_id)
        self.check_object_permissions(request, document)

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.VIEW,
            object_type="UploadedDocument",
            object_id=document.pk,
            description=f"Stažení dokumentu {document.document_type} (ID: {document.pk})",
        )

        file_handle = document.document.open("rb")
        return FileResponse(file_handle, as_attachment=True, filename=document.document.name)


class StudentPracticeCardView(APIView):
    """
    Returns detailed information about a specific StudentPractice.

    Added IsStudentPracticeAccessible permission to prevent
    any authenticated user from viewing another student's personal data,
    documents, and evaluations (IDOR vulnerability).
    """

    permission_classes = [IsAuthenticated, IsStudentPracticeAccessible]

    @extend_schema(
        summary="Get student practice card",
        description="Returns detailed information about a specific student practice. **Permissions: Authenticated User**",
        tags=["Student Practices"],
        parameters=[
            OpenApiParameter(
                name="student_practice_id",
                location=OpenApiParameter.PATH,
                type=int,
                description="ID of the student practice",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=StudentPracticeCardSerializer,
                description="Student practice details",
            ),
            404: OpenApiResponse(description="StudentPractice not found"),
        },
    )
    def get(self, request, student_practice_id):
        student_practice = get_object_or_404(
            StudentPractice.objects.select_related(
                "user",
                "practice__subject__department",
                "practice__employer",
                "practice__contact_user",
                "contract_document",
                "content_document",
                "feedback_document",
            ),
            pk=student_practice_id,
        )
        # enforce object-level permission (student owner, professor, admin, etc.)
        self.check_object_permissions(request, student_practice)

        serializer = StudentPracticeCardSerializer(student_practice, context={"request": request})

        # Opakovaná zobrazení stejné karty stejným uživatelem se do historie nezapisují
        # častěji než jednou za hodinu (jinak historii zahlcuje šum).
        recently_viewed = ActionLog.objects.filter(
            user=request.user,
            action_type=ActionLogType.VIEW,
            object_type="StudentPractice",
            object_id=student_practice.student_practice_id,
            action_description__startswith="Zobrazení karty přihlášky",
            action_date__gte=timezone.now() - timedelta(hours=1),
        ).exists()
        if not recently_viewed:
            ActionLogService.log(
                user=request.user,
                action_type=ActionLogType.VIEW,
                object_type="StudentPractice",
                object_id=student_practice.student_practice_id,
                description=f"Zobrazení karty přihlášky ID {student_practice.student_practice_id}",
            )

        return Response(serializer.data, status=status.HTTP_200_OK)


# ========================================================================
# State Machine Endpoints pro StudentPractice
# ========================================================================


class TransitionStudentPracticeView(APIView):
    """
    POST /api/student-practices/{student_practice_id}/transition/
    Provede přechod stavu studentské praxe podle state machine.
    Permissions: IsStagTeacher or IsGarantPraxe or IsAdminUser
    """

    permission_classes = [
        IsAuthenticated,
        IsNotCancelled,
        IsStagTeacher | IsGarantPraxe | IsAdminUser | IsStagStudent | IsOrganizationApproverForStudentPractice,
    ]

    @extend_schema(
        summary="Transition student practice workflow state",
        description="Provede přechod stavu studentské praxe podle definovaného state machine.",
        tags=["Student Practices"],
        request=TransitionStudentPracticeSerializer,
        responses={200: ListStudentPracticeSerializer},
    )
    def post(self, request, student_practice_id):
        student_practice = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, student_practice)
        serializer = TransitionStudentPracticeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        from student_practices.models import StudentPracticeWorkflowState

        target_state = StudentPracticeWorkflowState(serializer.validated_data["target_state"])
        reason = serializer.validated_data.get("reason", "")

        # T1/C06-A (finding 1): centrální brána do CONTRACTED na API hranici —
        # obě nezávislé osy musí držet (včetně vlastní osy aktéra). Bez obou
        # os → 400 bez jediného zápisu; žádný aktér si nezapíše cizí osu
        # (zápis vlastní osy dělá služba přes record_own_approval_axis).
        if target_state == StudentPracticeWorkflowState.CONTRACTED and student_practice.workflow_state != (
            StudentPracticeWorkflowState.CONTRACTED
        ):
            actor = request.user
            would_school = bool(student_practice.school_approved) or not (
                isinstance(actor, OrganizationUser) or isinstance(actor, StudentUser)
            )
            would_employer = bool(student_practice.employer_approved) or isinstance(actor, OrganizationUser)
            # Externí praxe nemá EmployerProfile — stačí školní osa.
            is_external = student_practice.practice is not None and getattr(student_practice.practice, "is_external", False)
            required_axes = (("school", would_school),) if is_external else (("school", would_school), ("employer", would_employer))
            if not all(holds for _label, holds in required_axes):
                missing = [label for label, holds in required_axes if not holds]
                return Response(
                    {
                        "error_code": "AXES_INCOMPLETE",
                        "detail": (
                            f"Přechod do CONTRACTED vyžaduje obě nezávislé schvalovací osy (T1/C06-A) — chybí osa: {', '.join(missing)}."
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        try:
            from student_practices.services import StudentPracticeService

            sp = StudentPracticeService.transition_student_practice_state(
                sp=student_practice,
                target_state=target_state,
                actor=request.user,
                reason=reason,
            )
        except ValueError as e:
            # kapacitní omezení se vrací standardním chybovým kódem pro FE mapping
            if str(e) == "CAPACITY_FULL":
                return Response(
                    {"error_code": "CAPACITY_FULL", "detail": "Kapacita partnera je plně obsazena"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if isinstance(e, ContractDocumentNotApprovedError):
                return Response({"error_code": e.error_code, "detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ListStudentPracticeSerializer(sp, context={"request": request}).data)


class WithdrawStudentPracticeView(APIView):
    """
    POST /api/student-practices/{student_practice_id}/withdraw/
    Student stáhne svou žádost (pouze ve stavu APPLIED nebo PRELIMINARY_APPROVED).
    Stav se změní na REJECTED.
    """

    permission_classes = [IsAuthenticated, IsStagStudent, IsStudentOwner]

    @extend_schema(
        summary="Withdraw a student application",
        description=(
            "Student stáhne svou žádost o praxi. Povoleno pouze ve stavu APPLIED nebo PRELIMINARY_APPROVED. Stav se změní na REJECTED."
        ),
        tags=["Student Practices"],
        responses={200: ListStudentPracticeSerializer},
    )
    def post(self, request, student_practice_id):
        sp = get_object_or_404(StudentPractice, pk=student_practice_id)

        # Object-level permission: only the student-owner can withdraw
        self.check_object_permissions(request, sp)

        from student_practices.services import _assert_no_pending_cancellation

        try:
            _assert_no_pending_cancellation(sp)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if sp.is_cancelled:
            return Response(
                {"detail": StudentPracticeMessages.CANCELLED_CANNOT_MODIFY},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Only APPLIED or PRELIMINARY_APPROVED
        allowed_states = (
            StudentPracticeWorkflowState.APPLIED,
            StudentPracticeWorkflowState.PRELIMINARY_APPROVED,
        )
        if sp.workflow_state not in allowed_states:
            return Response(
                {"detail": "Žádost lze stáhnout pouze ve stavu APPLIED nebo PRELIMINARY_APPROVED."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            from student_practices.services import withdraw_student_practice

            sp = withdraw_student_practice(sp=sp, actor=request.user)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ListStudentPracticeSerializer(sp, context={"request": request}).data)


class CancelStudentPracticeView(APIView):
    """
    POST /api/student-practices/{student_practice_id}/cancel/
    Stornuje studentskou praxi.
    Permissions: CanCancelStudentPractice
    """

    permission_classes = [IsAuthenticated, IsNotCancelled, CanCancelStudentPractice]

    @extend_schema(
        summary="Cancel a student practice",
        description="Stornuje studentskou praxi a zaznamená důvod storna.",
        tags=["Student Practices"],
        request=CancelStudentPracticeSerializer,
        responses={200: ListStudentPracticeSerializer},
    )
    def post(self, request, student_practice_id):
        student_practice = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, student_practice)
        serializer = CancelStudentPracticeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        reason = serializer.validated_data["reason"]
        try:
            if isinstance(request.user, StudentUser):
                # A-12 (BDD UC05 AC-02): student praxi stornuje okamžitě; garant
                # storno jen bere na vědomí přes resolve-cancellation.
                sp = StudentPracticeService.submit_cancellation_request(sp=student_practice, actor=request.user, reason=reason)
            else:
                # Nestudentští aktéři (org/garant/admin dle CanCancelStudentPractice)
                # zachovávají dosavadní chování — okamžité storno bez blokace studenta.
                sp = StudentPracticeService.cancel_student_practice(sp=student_practice, actor=request.user, reason=reason)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ListStudentPracticeSerializer(sp, context={"request": request}).data)


class ResolveCancellationView(APIView):
    """
        POST /api/student-practices/{student_practice_id}/resolve-cancellation/
        Garant vezme storno přihlášky na vědomí — odblokuje studentovi podání nové žádosti
    Permissions: garant (profesor VY/VK nebo is_garant_praxe)
        dané katedry nebo admin.
    """

    permission_classes = [IsAuthenticated, IsGarantForStudentPractice]

    @extend_schema(
        summary="Acknowledge (take note of) a cancelled student practice",
        description=(
            "Garant vezme storno přihlášky studenta na vědomí (nastaví cancellation_resolved_at). "
            "Storno se tím nemění (je nevratné); student může podat novou žádost. "
            "**Permissions: Garant praxe (VY/VK profesor nebo is_garant_praxe) dané katedry, Admin**"
        ),
        tags=["Student Practices"],
        responses={
            200: ListStudentPracticeSerializer,
            400: OpenApiResponse(description="Storno neexistuje nebo je již vyřešeno"),
            403: OpenApiResponse(description="Permission denied"),
            404: OpenApiResponse(description="StudentPractice not found"),
        },
    )
    def post(self, request, student_practice_id):
        student_practice = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, student_practice)

        try:
            sp = StudentPracticeService.resolve_cancellation(sp=student_practice, actor=request.user)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ListStudentPracticeSerializer(sp, context={"request": request}).data)


# ===================================================================
# Document generation views (contract, content, report, feedback)
# ===================================================================


class StudentPracticeContractDownloadView(APIView):
    """
    Generates and downloads a Czech internship contract (.docx)
    for the given StudentPractice.
    """

    permission_classes = [IsAuthenticated, IsNotCancelled, IsStudentPracticeAccessible]

    @extend_schema(
        summary="Download generated contract",
        description="Generates a Czech internship contract (.docx) from STAG data + template.",
        tags=["Documents"],
        parameters=[
            OpenApiParameter(
                name="student_practice_id",
                location=OpenApiParameter.PATH,
                type=int,
                description="StudentPractice ID",
            ),
        ],
        responses={
            200: OpenApiResponse(response=OpenApiTypes.BINARY, description="Generated .docx file"),
            403: OpenApiResponse(description="Permission denied"),
            404: OpenApiResponse(description="StudentPractice not found"),
        },
    )
    def get(self, request, student_practice_id):
        sp = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, sp)

        from student_practices.services import generate_contract

        try:
            # Ticket je jen v šifrovaném JWT claimu a má ho pouze student.
            # Organizace a garant použijí data uložená při jeho posledním přihlášení.
            ticket = ticket_from_token(request.auth) if request.user.pk == sp.user_id else ""
            buffer = generate_contract(sp, ticket=ticket or None)
        except InvalidStagTicketError:
            # A-10: fail-closed — STAG se nevolá, uživatel se musí znovu přihlásit
            return Response(
                {"error_code": "STAG_TICKET_INVALID", "detail": "STAG přihlášení není platné — přihlaste se prosím znovu."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        filename = f"smlouva_{sp.student_practice_id}.docx"

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.VIEW,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Vygenerována smlouva pro praxi ID {sp.student_practice_id}",
        )

        return FileResponse(
            buffer,
            as_attachment=True,
            filename=filename,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )


class StudentPracticeContentDownloadView(APIView):
    """Generates and downloads a work content description (Pracovní náplň)."""

    permission_classes = [IsAuthenticated, IsNotCancelled, IsStudentPracticeAccessible]

    @extend_schema(
        summary="Download work content description",
        description="Generates a Pracovní náplň (.docx) document.",
        tags=["Documents"],
        parameters=[
            OpenApiParameter(name="student_practice_id", location=OpenApiParameter.PATH, type=int),
        ],
        responses={200: OpenApiResponse(response=OpenApiTypes.BINARY), 403: OpenApiResponse(), 404: OpenApiResponse()},
    )
    def get(self, request, student_practice_id):
        sp = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, sp)

        from student_practices.services import generate_content_document

        buffer = generate_content_document(sp)
        filename = f"napln_prace_{sp.student_practice_id}.docx"

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.VIEW,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Vygenerována pracovní náplň pro praxi ID {sp.student_practice_id}",
        )

        return FileResponse(
            buffer,
            as_attachment=True,
            filename=filename,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )


class StudentPracticeReportDownloadView(APIView):
    """Generates and downloads a practice report/log (Výkaz odborné praxe)."""

    permission_classes = [IsAuthenticated, IsNotCancelled, IsStudentPracticeAccessible]

    @extend_schema(
        summary="Download practice report/log",
        description="Generates a Výkaz odborné praxe (.docx) document.",
        tags=["Documents"],
        parameters=[
            OpenApiParameter(name="student_practice_id", location=OpenApiParameter.PATH, type=int),
        ],
        responses={200: OpenApiResponse(response=OpenApiTypes.BINARY), 403: OpenApiResponse(), 404: OpenApiResponse()},
    )
    def get(self, request, student_practice_id):
        sp = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, sp)

        from student_practices.services import generate_report

        buffer = generate_report(sp)
        filename = f"vykaz_{sp.student_practice_id}.docx"

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.VIEW,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Vygenerován výkaz praxe pro praxi ID {sp.student_practice_id}",
        )

        return FileResponse(
            buffer,
            as_attachment=True,
            filename=filename,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )


class StudentPracticeFeedbackDownloadView(APIView):
    """Generates and downloads a practice evaluation form (Hodnocení odborné praxe)."""

    permission_classes = [IsAuthenticated, IsNotCancelled, IsStudentPracticeAccessible]

    @extend_schema(
        summary="Download evaluation form",
        description="Generates a Hodnocení odborné praxe (.docx) document.",
        tags=["Documents"],
        parameters=[
            OpenApiParameter(name="student_practice_id", location=OpenApiParameter.PATH, type=int),
        ],
        responses={200: OpenApiResponse(response=OpenApiTypes.BINARY), 403: OpenApiResponse(), 404: OpenApiResponse()},
    )
    def get(self, request, student_practice_id):
        sp = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, sp)

        from student_practices.services import generate_feedback_form

        buffer = generate_feedback_form(sp)
        filename = f"hodnoceni_{sp.student_practice_id}.docx"

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.VIEW,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Vygenerován formulář hodnocení pro praxi ID {sp.student_practice_id}",
        )

        return FileResponse(
            buffer,
            as_attachment=True,
            filename=filename,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )


class ReapplyToPracticeView(APIView):
    """Allows a student to re-apply to a practice after their previous application was rejected or cancelled."""

    permission_classes = [IsAuthenticated, IsStagStudent]

    @extend_schema(
        summary="Re-apply to practice",
        description="Creates a new student practice application after a previous one was rejected or cancelled.",
        tags=["Applications"],
        parameters=[OpenApiParameter(name="practice_id", location=OpenApiParameter.PATH, type=int)],
        request=None,
        responses={
            201: StudentPracticeCardSerializer,
            400: OpenApiResponse(description="Validation error (capacity, duplicate, state)"),
            403: OpenApiResponse(),
            404: OpenApiResponse(),
        },
    )
    def post(self, request, practice_id):
        get_object_or_404(Practice, pk=practice_id)
        student = request.user
        try:
            sp = StudentPracticeService.reapply_to_practice(student, practice_id)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.APPLY,
            object_type="StudentPractice",
            object_id=sp.student_practice_id,
            description=f"Student znovu požádal o praxi ID {practice_id} (nové SP ID {sp.student_practice_id})",
        )

        serializer = StudentPracticeCardSerializer(sp, context={"request": request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class EvaluationViewSet(ModelViewSet):
    """
    API ViewSet for mentor evaluations.

    Autorizace (BE-002): queryset je scopovaný na přihlášky přístupné
    žadateli + objektový ``CanAccessEvaluation`` — cizí aktér nečte ani
    nemutuje cizí evaluace (žádná cizí identita v odpovědi, žádná mutace).
    """

    queryset = Evaluation.objects.select_related("student_practice", "evaluated_by")
    serializer_class = EvaluationSerializer
    permission_classes = [IsAuthenticated, CanAccessEvaluation]

    def get_queryset(self):
        from student_practices.utils import student_practice_scope_q

        accessible_sp = StudentPractice.objects.filter(student_practice_scope_q(self.request.user)).values("pk")
        return Evaluation.objects.select_related("student_practice", "evaluated_by").filter(student_practice_id__in=accessible_sp)

    def create(self, request, *args, **kwargs):
        from django.core.files.base import ContentFile

        from student_practices.pdf_service import PDFEvaluationProtocolGenerator
        from student_practices.utils import user_can_access_student_practice

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        sp_id = serializer.validated_data.get("student_practice_id")
        sp = get_object_or_404(StudentPractice, pk=sp_id)

        # Objektová autorizace i při create (žádný object ještě neexistuje) —
        # cizí aktér nezakládá evaluaci na cizí přihlášce (BE-002).
        if not user_can_access_student_practice(request.user, sp):
            raise PermissionDenied("K této přihlášce nemáte oprávnění.")

        if sp.workflow_state != StudentPracticeWorkflowState.ENDED:
            return Response(
                {
                    "error_code": "EVALUATION_NOT_ENDED",
                    "detail": "Evaluace je dostupná až po ukončení praxe",
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        if Evaluation.objects.filter(student_practice=sp).exists():
            return Response(
                {"detail": "Evaluace pro tuto praxi již byla odeslána."},
                status=status.HTTP_409_CONFLICT,
            )

        evaluation = serializer.save(evaluated_by=request.user)

        # Auto-generate PDF protocol
        try:
            pdf_bytes = PDFEvaluationProtocolGenerator.generate_pdf(evaluation)
            filename = f"eval_protocol_sp_{sp.student_practice_id}.pdf"
            evaluation.pdf_protokol.save(filename, ContentFile(pdf_bytes), save=True)
        except Exception as e:
            logger.error(f"Failed to generate evaluation PDF protocol: {e}")

        ActionLogService.log(
            user=request.user,
            action_type=ActionLogType.CREATE,
            object_type="Evaluation",
            object_id=evaluation.evaluation_id,
            description=f"Mentorská evaluace vytvořena pro SP #{sp.student_practice_id}",
        )

        # Garant se musí dozvědět o odeslané evaluaci.
        # In-app notifikace se vytváří přímo (ne v on_commit), aby vznikla i v transakci/testu;
        # e-mail si služba posílá sama přes on_commit.
        try:
            from notifications.services import NotificationService

            NotificationService.notify_garant_evaluation_submitted(evaluation)
        except Exception:
            logger.exception("Notifikace garanta o evaluaci se nepodařila")

        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)


class ExternalEvaluationView(APIView):
    """R-10/WP-15: veřejné hodnocení individuální praxe externím mentorem.

    Bez přihlášení — autorizace je výhradně podepsaný token z e-mailu.
    GET vrací jen bezpečná data pro formulář, POST uloží jedinou evaluaci
    (``evaluated_by=NULL``, jméno externího mentora). Odkaz po odeslání
    přestává platit.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        summary="Get external evaluation form data",
        description="Veřejný formulář hodnocení individuální praxe (podepsaný odkaz z e-mailu).",
        tags=["Student Practices"],
        parameters=[
            OpenApiParameter(
                name="token",
                location=OpenApiParameter.PATH,
                type=str,
                description="Podepsaný token z e-mailu (platnost 30 dní)",
            ),
        ],
        responses={
            200: ExternalEvaluationDataSerializer,
            400: OpenApiResponse(description="Odkaz je neplatný nebo vypršel."),
            409: OpenApiResponse(description="Hodnocení už bylo odesláno."),
        },
    )
    def get(self, request, token):
        try:
            sp = resolve_external_evaluation(token)
        except ExternalEvaluationError as exc:
            return Response({"detail": exc.detail}, status=exc.status_code)

        practice = sp.practice
        external_info = practice.external_employer
        data = {
            "practice_title": practice.title,
            "student_name": sp.user.full_name if sp.user else "",
            "employer_name": (external_info.name if external_info else "") or practice.title,
            "contact_name": external_evaluator_contact(sp)[1],
            "start_date": sp.start_date or practice.start_date,
            "end_date": sp.end_date or practice.end_date,
            "hours_completed": sp.hours_completed,
        }
        return Response(ExternalEvaluationDataSerializer(instance=data).data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Submit external evaluation",
        description="Bez přihlášení; platí jen pro individuální praxi v stavu ENDED a jen jednou.",
        tags=["Student Practices"],
        parameters=[
            OpenApiParameter(
                name="token",
                location=OpenApiParameter.PATH,
                type=str,
                description="Podepsaný token z e-mailu (platnost 30 dní)",
            ),
        ],
        request=ExternalEvaluationSubmitSerializer,
        responses={
            201: EvaluationSerializer,
            400: OpenApiResponse(description="Neplatný odkaz nebo neplatná data."),
            409: OpenApiResponse(description="Hodnocení už bylo odesláno."),
        },
    )
    def post(self, request, token):
        from django.core.files.base import ContentFile

        from student_practices.pdf_service import PDFEvaluationProtocolGenerator

        try:
            sp = resolve_external_evaluation(token)
        except ExternalEvaluationError as exc:
            return Response({"detail": exc.detail}, status=exc.status_code)

        serializer = ExternalEvaluationSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        evaluator_name = external_evaluator_contact(sp)[1]

        try:
            with transaction.atomic():
                locked_sp = lock_student_practice(sp.pk)
                if Evaluation.objects.filter(student_practice=locked_sp).exists():
                    return Response({"detail": ALREADY_EVALUATED_DETAIL}, status=status.HTTP_409_CONFLICT)
                evaluation = serializer.save(
                    student_practice=locked_sp,
                    evaluated_by=None,
                    external_evaluator_name=evaluator_name,
                )
        except IntegrityError:
            # Souběh dvou odeslání: OneToOne drží jen jednu evaluaci.
            return Response({"detail": ALREADY_EVALUATED_DETAIL}, status=status.HTTP_409_CONFLICT)

        try:
            pdf_bytes = PDFEvaluationProtocolGenerator.generate_pdf(evaluation)
            filename = f"eval_protocol_sp_{sp.student_practice_id}.pdf"
            evaluation.pdf_protokol.save(filename, ContentFile(pdf_bytes), save=True)
        except Exception as e:
            logger.error(f"Failed to generate external evaluation PDF protocol: {e}")

        return Response(EvaluationSerializer(evaluation).data, status=status.HTTP_201_CREATED)


class StudentPracticeHistoryView(APIView):
    """
    GET /api/student-practices/{student_practice_id}/history/
    Vrací chronologický seznam ActionLog záznamů pro danou StudentPractice.
    Přístup: student (owner), profesor, garant, organizace, admin.
    """

    permission_classes = [IsAuthenticated, IsStudentPracticeAccessible]

    @extend_schema(
        summary="Get ActionLog history for a student practice",
        description="Returns a chronological list of ActionLog entries for the given StudentPractice.",
        tags=["Student Practices"],
        responses={200: ActionLogSerializer(many=True)},
    )
    def get(self, request, student_practice_id):
        sp = get_object_or_404(StudentPractice, pk=student_practice_id)
        self.check_object_permissions(request, sp)

        logs = (
            ActionLog.objects.filter(
                object_type="StudentPractice",
                object_id=sp.student_practice_id,
            )
            .select_related("user")
            .order_by("-action_date")
        )

        serializer = ActionLogSerializer(logs, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class ConfirmContractView(APIView):
    """
    Confirms contract receipt and updates contract status.

    Veškerou byznys logiku drží ``StudentPracticeService.confirm_contract``;
    view jen parsuje nepovinné ``contract_received_date`` (ISO, jen školní
    aktér) a překládá chyby (CAPACITY_FULL → 400).

    Při potvrzení se ověřuje kapacita praxe
    (approved_count < available_positions) se select_for_update —
    plná kapacita → 400 CAPACITY_FULL. Po skutečném přechodu do CONTRACTED
    se posílá notifikace studentovi (APPLICATION_CONTRACTED) i organizaci
    o alokaci (verb ALLOCATION_ORG).

    Autorizace (BE-001/REQ-011): objektový guard — jen vlastní scope
    (vlastník-student, zaměstnavatel, pedagog dané katedry/předmětu, admin)
    + IsNotCancelled. Cizí aktér → 403 bez mutace, a to dřív než kapacita.
    T1 (C06-A nezávislé osy, rozhodnutí 2026-10-09): aktér zapíše JEN svou
    vlastní approval osu (OrganizationUser → employer; pedagog/admin →
    school; owner-student → pouze potvrzení přijetí, žádná osa). CONTRACTED
    + approval_status=APPROVED postupuje JEN při požadovaných osách
    schválených touto akcí (nebo již dříve) a schválené smlouvě (A-11);
    u externí praxe stačí školní osa (D-1/F-28). Ve AWAITING_DOCUMENTS školní
    potvrzení navíc schválí nahraný PENDING smluvní dokument (rozhodnutí 2A).
    Když praxe nepostoupí, odpověď nese ``blocked_reason``
    (AXES_INCOMPLETE / CONTRACT_NOT_APPROVED) a český ``detail``.
    """

    permission_classes = [IsAuthenticated, IsNotCancelled, CanConfirmContract]

    @extend_schema(
        summary="Confirm contract receipt",
        description=(
            "Zapíše vlastní approval osu aktéra; do stavu CONTRACTED s approval_status=APPROVED "
            "přepne jen při obou schválených osách (s kapacitní kontrolou)."
        ),
        tags=["Student Practices"],
        responses={
            200: OpenApiResponse(description="Contract confirmed"),
            400: OpenApiResponse(description="CAPACITY_FULL — kapacita partnera je plně obsazena"),
        },
    )
    @retry_on_deadlock
    @transaction.atomic
    def post(self, request, pk):
        sp = get_object_or_404(StudentPractice, pk=pk)

        # Objektová autorizace — cizí aktér je odmítnut ještě před
        # kapacitní kontrolou a jakýmkoli zápisem (fail-closed).
        self.check_object_permissions(request, sp)

        received_date = None
        raw_date = request.data.get("contract_received_date")
        if raw_date not in (None, ""):
            try:
                received_date = date.fromisoformat(str(raw_date))
            except ValueError:
                return Response(
                    {"detail": "Datum přijetí smlouvy musí být ve formátu YYYY-MM-DD."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        try:
            result = StudentPracticeService.confirm_contract(pk, request.user, received_date)
        except ValueError as exc:
            if str(exc) == "CAPACITY_FULL":
                return Response(
                    {"error_code": "CAPACITY_FULL", "detail": "Kapacita partnera je plně obsazena"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(result, status=status.HTTP_200_OK)
