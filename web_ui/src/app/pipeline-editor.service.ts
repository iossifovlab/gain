import { inject, Injectable } from '@angular/core';
import { environment } from '../../environments/environment';
import { HttpClient, HttpErrorResponse, HttpParams, HttpResponse } from '@angular/common/http';
import { catchError, forkJoin, map, Observable, of, switchMap, tap, throwError } from 'rxjs';
import {
  AggregatorConfig,
  AnnotatorConfig,
  AttributeAggregatorState,
  AttributeAggregatorsResponse,
  AnnotatorAttribute,
  AttributePage,
  ResourceAnnotatorConfigs,
  ResourcePage,
  AggregatorsResponse
} from './new-annotator/annotator';

/**
 * The error of an editor request that needs a pipeline still being built.
 *
 * While the build of the pipeline runs, `annotator_attributes`,
 * `annotator_yaml`, `pipeline_attributes` and `annotator_aggregators` answer
 * 202 with `{"status": "loading"}` (iossifovlab/gain#2654). The caller asks
 * again after `pipeline_status` reports the pipeline `loaded`.
 */
export class PipelineLoadingError extends Error {
  public constructor() {
    super('The pipeline is loading.');
    this.name = 'PipelineLoadingError';
  }
}

/** The status of an editor answer while the build of the pipeline runs. */
const PIPELINE_LOADING_STATUS = 202;

/** Return the body of an editor answer, or throw for a 202. */
function bodyOfLoadedPipeline<T>(response: HttpResponse<T>): T {
  if (response.status === PIPELINE_LOADING_STATUS) {
    throw new PipelineLoadingError();
  }
  return response.body;
}

/** Let a `PipelineLoadingError` through the error mapping of a request. */
function passLoading<T>(mapError: (err: HttpErrorResponse) => Observable<T>) {
  return (err: unknown): Observable<T> => err instanceof PipelineLoadingError
    ? throwError(() => err)
    : mapError(err as HttpErrorResponse);
}

@Injectable({
  providedIn: 'root',
})
export class PipelineEditorService {
  private getAnnotatorsUrl = `${environment.apiPath}/editor/annotator_types`;
  private getAnnotatorConfigUrl = `${environment.apiPath}/editor/annotator_config`;
  private getResourcesUrl = `${environment.apiPath}/resources`;
  private getAttributesUrl = `${environment.apiPath}/editor/annotator_attributes`;
  private getAnnotatorYmlUrl = `${environment.apiPath}/editor/annotator_yaml`;
  private getPipelineAttributesUrl = `${environment.apiPath}/editor/pipeline_attributes`;
  private getResourceTypesUrl = `${environment.apiPath}/resources/types`;
  private getResourceAnnotatorsUrl = `${environment.apiPath}/editor/resource_annotators`;
  private getAggregatorsUrl = `${environment.apiPath}/editor/aggregators`;
  private getAttributesAggregatorsUrl = `${environment.apiPath}/editor/annotator_aggregators`;
  private readonly http = inject(HttpClient);

  private getCSRFToken(): string {
    let res = '';
    const value = `; ${document.cookie}`;
    const parts = value.split('; csrftoken=');
    if (parts.length === 2) {
      res = parts.pop().split(';').shift();
    }
    return res;
  }

  public getAnnotators(): Observable<string[]> {
    return this.http.get<string[]>(this.getAnnotatorsUrl);
  }

  public getAnnotatorConfig(annotator: string, resourcesJsonString?: string): Observable<AnnotatorConfig> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };
    // eslint-disable-next-line camelcase
    const body = { annotator_type: annotator };
    if (resourcesJsonString) {
      Object.assign(body, JSON.parse(resourcesJsonString));
    }

    return this.http.post(
      this.getAnnotatorConfigUrl,
      body,
      options
    ).pipe(
      map((response: object) => AnnotatorConfig.fromJson(response)),
      switchMap(config => {
        const resourceObservables = config.resources.filter(r => r.fieldType === 'resource')
          .map(r =>
            this.getResources(r.resourceType).pipe(
              tap(values => {
                r.possibleValues = values;
              })
            )
          );

        if (resourceObservables.length === 0) {
          return of(config);
        }

        return forkJoin(resourceObservables).pipe(map(() => config));
      }),
      catchError(() => throwError(() => new Error('Error occurred!')))
    );
  }


  public getResources(annotatorType: string): Observable<string[]> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };
    return this.http.get<string[]>(
      `${this.getResourcesUrl}?type=${annotatorType}`,
      options
    );
  }

  public getPipelineAttributes(
    pipelineId: string,
    attributeType: string,
  ): Observable<string[]> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };
    return this.http.get<string[]>(
      `${this.getPipelineAttributesUrl}?pipeline_id=${pipelineId}&attribute_type=${attributeType}`,
      {...options, observe: 'response'}
    ).pipe(
      map(bodyOfLoadedPipeline),
      catchError(passLoading(() => throwError(() => new Error('Error occurred!'))))
    );
  }

  public getAttributes(
    pipelineId: string,
    annotatorType: string,
    resources: object,
    searchValue?: string,
    page?: number
  ): Observable<AttributePage> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };

    const body = {
      // eslint-disable-next-line camelcase
      pipeline_id: pipelineId,
      // eslint-disable-next-line camelcase
      annotator_type: annotatorType,
      search: searchValue,
      page: page ?? 0
    };

    return this.http.post<AttributePage>(
      this.getAttributesUrl,
      Object.assign(body, resources),
      {...options, observe: 'response'}
    ).pipe(
      map(bodyOfLoadedPipeline),
      map((response: object) => AttributePage.fromJson(response)),
      catchError(passLoading((err: HttpErrorResponse) => {
        switch (err.status) {
          case 400: return throwError(() => new Error((err.error as {error: string})['error']));
          default: return throwError(() => new Error('Error occurred!'));
        }
      }))
    );
  }

  public getAnnotatorYml(
    pipelineId: string,
    annotatorType: string,
    resources: object,
    attributes: AnnotatorAttribute[],
  ): Observable<string> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };

    const extractedAttributes = attributes.map(({ name, source, internal, selectedAggregator, parameterValue }) => ({
      name: name,
      source: source,
      internal: internal,
      ...selectedAggregator && {
        aggregator: {
          // eslint-disable-next-line camelcase
          aggregator_type: selectedAggregator,
          ...parameterValue && { parameters: [parameterValue] }
        }
      }}));

    const body = {
      // eslint-disable-next-line camelcase
      pipeline_id: pipelineId,
      // eslint-disable-next-line camelcase
      attributes: extractedAttributes,
      // eslint-disable-next-line camelcase
      annotator_type: annotatorType,
    };
    return this.http.post<string>(
      this.getAnnotatorYmlUrl,
      Object.assign(body, resources),
      {...options, observe: 'response'}
    ).pipe(
      map(bodyOfLoadedPipeline),
      catchError(passLoading((err: HttpErrorResponse) => {
        switch (err.status) {
          case 400: return throwError(() => new Error((err.error as {error: string})['error']));
          default: return throwError(() => new Error('Error occurred!'));
        }
      })));
  }

  public getResourceTypes(): Observable<string[]> {
    return this.http.get<string[]>(this.getResourceTypesUrl);
  }

  public getResourcesBySearch(value: string, type: string, page?: number): Observable<ResourcePage> {
    let params = new HttpParams();
    if (type && type !== 'All') {
      params = params.set('type', type);
    }
    if (value !== '') {
      params = params.set('search', value);
    }
    if (page) {
      params = params.set('page', page);
    }
    return this.http.get<ResourcePage>(`${this.getResourcesUrl}/search`, { params: params })
      .pipe(
        map((response) => ResourcePage.fromJson(response)),
        catchError((err: HttpErrorResponse) => {
          switch (err.status) {
            // A search term the endpoint cannot read is a 400 (gain#632).
            // It used to be a 500 -- the request crashed on the term -- and
            // this mapped that crash to the message. A 500 now means the
            // repository's search index is broken, which is not something
            // the user can fix by retyping, so it falls through to the
            // generic message rather than being blamed on the search.
            case 400: return throwError(() => new Error('Invalid search value'));
            default: return throwError(() => new Error('Error occurred!'));
          }
        }
        )
      );
  }

  public getResourceAnnotators(resourceId: string): Observable<ResourceAnnotatorConfigs> {
    return this.http.get<ResourceAnnotatorConfigs[]>(`${this.getResourceAnnotatorsUrl}?resource_id=${resourceId}`)
      .pipe(map((response) => ResourceAnnotatorConfigs.fromJson(response)));
  }

  public getPipelineAttributesNames(
    pipelineId: string,
    attributeType?: string,
  ): Observable<string[]> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };

    let url = `${this.getPipelineAttributesUrl}?pipeline_id=${pipelineId}`;
    if (attributeType) {
      url += `&attribute_type=${attributeType}`;
    }
    return this.http.get<string[]>(
      url,
      {...options, observe: 'response'}
    ).pipe(
      map(bodyOfLoadedPipeline),
      catchError(passLoading(() => throwError(() => new Error('Error occurred!'))))
    );
  }

  public getAggregators(): Observable<AggregatorConfig[]> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };

    return this.http.get<AggregatorsResponse[]>(
      this.getAggregatorsUrl,
      options
    ).pipe(map((response: AggregatorsResponse[]) =>
      response.map(a => ({
        aggregatorType: a.aggregator_type,
        parametrized: a.parametrized,
        ...a.default_parameter_value !== undefined && { defaultParameterValue: a.default_parameter_value }
      }))
    ));
  }

  public getAttributesAggregators(
    annotatorType: string,
    pipelineId: string,
    resources: object,
    selectedAttributeSources: string[]
  ): Observable<AttributeAggregatorState[]> {
    const options = { headers: {'X-CSRFToken': this.getCSRFToken()}, withCredentials: true };

    /* eslint-disable camelcase*/
    const body = {
      annotator_type: annotatorType,
      pipeline_id: pipelineId,
      attribute_sources: selectedAttributeSources,
      ...resources
    };
    /* eslint-enable */

    return this.http.post<AttributeAggregatorsResponse>(
      this.getAttributesAggregatorsUrl,
      body,
      {...options, observe: 'response'}
    ).pipe(map(bodyOfLoadedPipeline), map((configs) =>
      Object.entries(configs).map(([source, config]) => ({
        source: source,
        aggregators: config?.aggregators ?? [],
        defaultAggregator: config?.default_aggregator ?? null,
        selectedAggregator: config?.default_aggregator ?? null,
        parameterValue: null,
      }))
    ));
  }
}
