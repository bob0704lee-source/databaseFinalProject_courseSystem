from django.urls import path

from . import views

urlpatterns = [
    path('auth/csrf', views.csrf),
    path('auth/login', views.login),
    path('auth/logout', views.logout),
    path('auth/me', views.me),
    path('auth/demo-accounts', views.demo_accounts),

    path('term', views.term),
    path('courses', views.courses),

    path('student/enrollments', views.student_enrollments),
    path('student/enrollments/<int:course_id>', views.student_drop),

    path('teacher/courses', views.teacher_courses),
    path('teacher/courses/<int:course_id>/roster', views.teacher_roster),
    path('teacher/enrollments/<int:enrollment_id>/score', views.teacher_score),

    path('agent/chat', views.agent_chat),
    path('agent/reset', views.agent_reset),
]
